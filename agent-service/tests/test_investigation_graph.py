"""LangGraph wiring; skipped when `pip install -r agent-service/requirements.txt` was not run."""
import unittest

from support import HAS_LANGGRAPH, load_alert


@unittest.skipUnless(HAS_LANGGRAPH, "langgraph not installed: pip install -r agent-service/requirements.txt")
class InvestigationGraphTests(unittest.TestCase):
    def setUp(self):
        from investigation_graph import RECURSION_LIMIT, build_graph, run_investigation
        from llm_client import LLMClient

        def run(alert, **options):
            # Never read a real key from the environment in tests: an unconfigured client makes no call.
            return run_investigation(alert, **{"llm_client": LLMClient(env={}), **options})
        self.build_graph, self.run, self.limit = build_graph, run, RECURSION_LIMIT

    def test_valid_alert_runs_to_the_investigator_and_holds_without_a_model(self):
        result = self.run(load_alert("cycle"))
        self.assertEqual([row["node"] for row in result["trace"]],
                         ["alert_context", "basic_profile", "evidence_check", "investigator", "human_review"])
        self.assertTrue(result["humanReviewRequired"])
        self.assertEqual(result["alertContext"]["ruleIds"], ["CYCLE"])
        self.assertEqual({row["source"] for row in result["evidence"]}, {"alert_context", "basic_profile"})
        self.assertEqual(result["profile"]["similarity"]["status"], "unavailable")
        # No risk source: a cycle alert with facts is investigated, never closed blind.
        self.assertEqual(result["gate"]["reasonCode"], "risk_unavailable_with_facts")
        self.assertEqual((result["status"], result["hold"]["category"], result["hold"]["reasonCode"]),
                         ("held", "model_failure", "llm_not_configured"))
        self.assertEqual(result["budget"]["llmCalls"], 0)

    def test_gate_closure_ends_the_run_as_closed(self):
        from synthetic_graphs import SCENARIOS

        class LowRisk:
            def score(self, alert, context=None):
                return {"status": "computed", "score": 0.1}

        result = self.run(SCENARIOS["normal_merchant"](), risk_source=LowRisk())
        self.assertEqual((result["status"], result["route"]), ("closed", "close"))
        self.assertTrue(result["gate"]["closureBasisFactIds"])

    def test_reference_set_is_bound_when_the_graph_is_built(self):
        from synthetic_graphs import SCENARIOS, dev_reference_set
        result = self.run(SCENARIOS["fan_in_mule"](), similarity_source=dev_reference_set())
        self.assertEqual(result["profile"]["similarity"]["status"], "computed")
        self.assertIn("JUST_BELOW_THRESHOLD", [hint["kind"] for hint in result["profile"]["hints"]])

    def test_rejected_alert_stops_the_graph(self):
        alert = load_alert("cycle")
        alert["ruleResult"]["ruleScore"] = 99
        result = self.run(alert)
        self.assertEqual((result["status"], result["reasonCodes"]), ("rejected", ["rule_result_mismatch"]))
        self.assertEqual(len(result["trace"]), 1)
        self.assertEqual(result["evidence"], [])

    def test_checkpointed_run_can_be_inspected_by_thread(self):
        from langgraph.checkpoint.memory import InMemorySaver
        saver = InMemorySaver()
        self.run(load_alert("fan_in"), checkpointer=saver, thread_id="alert-1")
        snapshot = self.build_graph(checkpointer=saver).get_state({"configurable": {"thread_id": "alert-1"}})
        self.assertEqual(snapshot.values["alertContext"]["ruleIds"], ["FAN_IN"])

    def test_graph_exposes_ppt_node_names_and_a_recursion_limit(self):
        from llm_client import LLMClient
        full = set(self.build_graph(llm_client=LLMClient(env={}), call_tool=lambda name, arguments: {},
                                    judge_enabled=True).get_graph().nodes)
        self.assertLessEqual({"alert_context", "basic_profile", "evidence_check", "investigator", "graph_tools",
                              "typology", "str_writer", "verifier", "report_judge", "human_review"}, full)
        gate_only = set(self.build_graph().get_graph().nodes)
        self.assertNotIn("investigator", gate_only)
        self.assertGreater(self.limit, 0)

    def test_rag_tools_or_judge_without_a_model_are_refused(self):
        with self.assertRaises(ValueError):
            self.build_graph(call_tool=lambda name, arguments: {})
        with self.assertRaises(ValueError):
            from llm_client import LLMClient
            self.build_graph(llm_client=LLMClient(env={}), judge_enabled=True)

    def test_full_run_hands_the_investigation_to_typology_draft_verification_and_a_person(self):
        from investigator import CHECKLIST, SCHEMA_NAME
        tool_calls, typology_payloads = [], []

        def investigation_step(payload):
            if not payload["toolHistory"]:
                return {"checklist": [{"itemId": item, "status": "unconfirmed", "factIds": []} for item in CHECKLIST],
                        "action": {"type": "call_tool", "tool": "find_cycles",
                                   # The target transfer closes the cycle, so it is found from the receiver.
                                   "accountKey": payload["accounts"][1]["accountKey"], "direction": None,
                                   "hops": 3, "windowHours": 168},
                        "conclusion": None, "rationale": "순환 경로를 확인한다."}
            cycle = next(row["factId"] for row in payload["facts"] if row["factId"].endswith(".cycleCount"))
            statuses = {"circularity": ("suspicious", [cycle]),
                        "onward_flow": ("suspicious", ["profile.sender.forwarding.passThroughRatio"]),
                        "source_pattern": ("benign", ["profile.receiver.flow.inCounterparties"]),
                        "counterparty_role": ("not_applicable", ["profile.sender.flow.outCount"]),
                        "amount_pattern": ("benign", ["profile.receiver.amounts.justBelowThresholdCount"]),
                        "repeat_cash": ("benign", ["profile.receiver.cash.inCount"])}
            return {"checklist": [{"itemId": item, "status": statuses[item][0], "factIds": statuses[item][1]}
                                  for item in CHECKLIST],
                    "action": {"type": "conclude", "tool": None, "accountKey": None, "direction": None,
                               "hops": None, "windowHours": None},
                    "conclusion": "suspicious", "rationale": "돈이 원래 계좌로 돌아왔다."}

        class Model:
            def call(self, *, name, payload, validate, **kwargs):
                if name == SCHEMA_NAME:
                    answer = investigation_step(payload)
                    validate(answer)
                else:
                    typology_payloads.append(payload)
                    answer = validate({"choice": "cycle", "factIds": [payload["facts"][0]["factId"]],
                                       "chunkIds": ["official:1"]})
                return {"status": "ok", "output": answer, "callsUsed": 1, "costUsd": 0.01, "responseId": "resp",
                        "usage": {"inputTokens": 10, "outputTokens": 3}}

        def tools(name, arguments):
            tool_calls.append(name)
            if name == "build_evidence_context":
                return {"contextId": "context", "corpusSha256": "document-version",
                        "citations": [{"chunkId": "official:1", "section": "1", "text": "근거"}]}
            if name == "generate_review_report":
                self.assertEqual(arguments["corpusSha256"], "document-version")
                return {"reportId": "draft", "contextId": "context"}
            if name == "get_citation":
                return {"citation": {"chunkId": arguments["chunkId"], "text": "근거"},
                        "sourceVerification": {"status": "snapshot_checked"}}
            return {"reportId": arguments["report"]["reportId"], "valid": True}

        result = self.run(load_alert("cycle"), llm_client=Model(), call_tool=tools)
        self.assertEqual(result["status"], "completed")
        self.assertEqual([row["node"] for row in result["trace"]][3:],
                         ["investigator", "graph_tools", "evidence_check", "investigator", "evidence_check",
                          "typology", "str_writer", "verifier", "human_review"])
        self.assertEqual(result["gate"]["loop"]["reasonCode"], "evidence_sufficient")
        # The investigator's suspicious evidence reaches typology, after the rule fact it must cite.
        handed = [row["factId"] for row in result["investigationFacts"]]
        cycle = next(fact for fact in handed if fact.endswith(".cycleCount"))
        self.assertEqual(set(handed[:2]), {cycle, "profile.sender.forwarding.passThroughRatio"})
        self.assertLessEqual(set(handed), {row["factId"] for row in typology_payloads[0]["facts"]})
        self.assertEqual(result["typology"]["choice"], "cycle")
        self.assertEqual(result["budget"]["llmCalls"], 3)
        self.assertTrue(result["humanReviewRequired"])
        self.assertFalse(result["readyForSubmission"])
        # The verifier also looks up the passage the hypothesis cites.
        self.assertEqual(tool_calls, ["build_evidence_context", "generate_review_report", "verify_review_report",
                                      "get_citation"])

    def test_typology_checks_the_evidence_id_and_no_longer_forces_a_closed_cycle(self):
        from investigation_steps import check_typology_choice
        from llm_client import LLMOutputError
        observed = {"alert.F1.ruleId": "fan_in", "alert.F2.ruleId": "cycle"}
        with self.assertRaises(LLMOutputError):
            check_typology_choice({"choice": "cycle", "factIds": ["alert.F1.ruleId"]}, observed, "cycle")
        with self.assertRaises(LLMOutputError):
            check_typology_choice({"choice": "fan_in", "factIds": ["alert.F2.ruleId"]}, observed, "cycle")
        # A closed cycle is looked at first, but another shape the facts show may be chosen.
        check_typology_choice({"choice": "fan_in", "factIds": ["alert.F1.ruleId"]}, observed, "cycle")
        check_typology_choice({"choice": "other", "factIds": ["alert.F1.ruleId"]}, observed, "cycle")
        check_typology_choice({"choice": "cycle", "factIds": ["alert.F2.ruleId"]}, observed, "cycle")
        check_typology_choice({"choice": "uncertain", "factIds": []}, observed, "cycle")
        # Repeated cash has no rule: it needs a fact that showed it, like the rule patterns do.
        cash = {"alert.signal.repeatCashDeposit.transactionCount": "repeat_cash"}
        check_typology_choice({"choice": "repeat_cash", "factIds": list(cash)}, cash, None)
        with self.assertRaises(LLMOutputError):
            check_typology_choice({"choice": "repeat_cash", "factIds": ["profile.receiver.flow.inCount"]}, cash, None)
        with self.assertRaises(LLMOutputError):
            check_typology_choice({"choice": "repeat_cash", "factIds": list(cash)}, {}, None)

    def test_typology_sees_the_alert_accounts_shape_and_the_cycles_the_investigation_found(self):
        from investigation_steps import typology_evidence

        def fact(fact_id, value):
            return {"factId": fact_id, "value": value, "evidenceTxIds": ["T0"], "source": "x"}

        evidence = [fact("profile.receiver.flow.inCounterparties", 5), fact("profile.receiver.flow.outCounterparties", 1),
                    fact("profile.sender.flow.outCounterparties", 3), fact("profile.sender.flow.inCount", 2),
                    fact("profile.sender.flow.inCounterparties", 9),
                    fact("inv.T1.cycleCount", 2), fact("inv.T2.cycleCount", 4), fact("inv.T2.flow.inCounterparties", 9),
                    fact("profile.receiver.amounts.largestSimilarAmountGroup", 7)]
        state = {"identity": {"targetTxId": "T0"}, "evidence": evidence,
                 "alertContext": {"findings": [], "target": {"fromAccountKey": "A", "toAccountKey": "B"}},
                 "investigation": {"decisions": [{"checklist": []}],
                                   "toolCalls": [{"callId": "T1", "arguments": {"accountKey": "B"}},
                                                 {"callId": "T2", "arguments": {"accountKey": "C"}}]}}
        facts, observed, preferred = typology_evidence(state)
        # Gathering at the receiver, splitting at the sender, a cycle through an alert account. A count of
        # one shows nothing, a sender that gathered is not fan-in, and another account's shape is its own.
        self.assertEqual(observed, {"profile.receiver.flow.inCounterparties": "fan_in",
                                    "profile.sender.flow.outCounterparties": "fan_out", "inv.T1.cycleCount": "cycle"})
        self.assertIsNone(preferred)
        shown = [row["factId"] for row in facts]
        self.assertEqual(shown[:3], list(observed))
        self.assertLessEqual({"profile.sender.flow.inCounterparties", "profile.sender.flow.inCount",
                              "profile.receiver.flow.outCounterparties"}, set(shown[3:6]))

    def test_typology_sees_the_typology_references_that_the_context_lists_last(self):
        from investigation_steps import MAX_TYPOLOGY_SOURCES, typology_sources

        def row(chunk, role=None):
            return {"chunkId": chunk, "section": "s", "text": "t", **({"citationRole": role} if role else {})}

        # As in the cycle demo: twelve reporting and due diligence provisions, then two references.
        provisions = [row(f"kr:{n}", "primary" if n % 2 else "supporting") for n in range(12)]
        references = [row("ref:underground", "policy_reference"), row("ref:gambling", "policy_reference")]
        sources = typology_sources({"citations": provisions + references})
        self.assertEqual(list(sources)[:2], ["ref:underground", "ref:gambling"])
        self.assertEqual(sources["ref:underground"]["role"], "policy_reference")
        self.assertEqual(len(sources), 14)
        crowded = typology_sources({"citations": provisions * 2 + references})   # duplicates collapse by ID
        self.assertLessEqual(len(crowded), MAX_TYPOLOGY_SOURCES)
        self.assertIn("ref:gambling", crowded)
        many = typology_sources({"citations": [row(f"kr:{n}", "supporting") for n in range(30)] + references})
        self.assertEqual(len(many), MAX_TYPOLOGY_SOURCES)
        self.assertIn("ref:gambling", many)
        # An index without roles keeps its own order.
        self.assertEqual(list(typology_sources({"citations": [row("a"), row("b")]})), ["a", "b"])

    def test_review_ranking_keeps_the_same_budget_and_respects_the_queue(self):
        from evaluate_investigation import review_ranking

        cases = [{"expectedLabel": label, "samplingWeight": 1.0} for label in (1, 0, 1)]
        rows = [
            {"targetTxId": "a", "needsReview": True, "reviewRiskScore": 10, "checklistSuspiciousCount": 2},
            {"targetTxId": "b", "needsReview": True, "reviewRiskScore": 50, "checklistSuspiciousCount": None},
            {"targetTxId": "c", "needsReview": False, "reviewRiskScore": 90, "checklistSuspiciousCount": 5},
        ]

        result = review_ranking(cases, rows, limit=1)
        self.assertEqual(result["queueSize"], 2)
        self.assertEqual(result["checklistsAvailable"], 1)
        self.assertEqual(result["ruleMl"]["reviewCount"], result["checklistThenRuleMl"]["reviewCount"])
        self.assertEqual(result["ruleMl"]["sample"]["tp"], 0)
        self.assertEqual(result["checklistThenRuleMl"]["sample"]["tp"], 1)
        self.assertEqual(result["checklistThenRuleMl"]["sample"]["fn"], 1)


if __name__ == "__main__":
    unittest.main()
