"""Investigator loop with a scripted fake LLM: every PPT stop condition (no network)."""
import unittest

from support import HAS_LANGGRAPH

from evidence_check import checklist_outcome, loop_decide
from investigation_state import make_budget
from graph_tools import NoExpansionSource, TOOL_SPECS
from investigator import CHECKLIST, fact_scope, make_validator, offered_tools, response_schema
from llm_client import LLMOutputError
from synthetic_graphs import SCENARIOS

GATE = {"version": "test", "riskCut": 0.5, "signalHints": ["CYCLE_PATH", "PASS_THROUGH", "RAPID_BURST",
                                                           "REPEATED_AMOUNTS", "JUST_BELOW_THRESHOLD"]}


class FixedRisk:
    def __init__(self, value):
        self.value = value

    def score(self, alert, context=None):
        return {"status": "computed", "score": self.value}


def checklist(**statuses):
    return [{"itemId": item, "status": statuses.get(item, ("unconfirmed", []))[0],
             "factIds": statuses.get(item, ("unconfirmed", []))[1]} for item in CHECKLIST]


def tool(name, account, **arguments):
    return {"type": "call_tool", "tool": name, "accountKey": account, "direction": None, "hops": None,
            "windowHours": None, **arguments}


CONCLUDE = {"type": "conclude", "tool": None, "accountKey": None, "direction": None, "hops": None, "windowHours": None}


def step(action, conclusion=None, **statuses):
    return {"checklist": checklist(**statuses), "action": action, "conclusion": conclusion, "rationale": "근거를 확인했다."}


class FakeLLM:
    """Scripted outputs run through the caller's validator, like LLMClient (minus the retry)."""

    def __init__(self, *outputs):
        self.outputs, self.calls = list(outputs), []

    def call(self, **kwargs):
        self.calls.append(kwargs)
        output = self.outputs.pop(0)
        base = {"name": kwargs["name"], "model": "fake", "callsUsed": 1, "latencyMs": 1, "costUsd": 0.001,
                "usage": {"inputTokens": 1000, "cachedTokens": 0, "outputTokens": 100, "reasoningTokens": 0},
                "attempts": [{"responseId": f"resp_{len(self.calls)}"}]}
        if output == "transient_failure":
            return {**base, "status": "held", "reasonCode": "llm_http_503", "errorClass": "transient",
                    "lastErrorCode": "llm_http_503", "output": None, "responseId": None}
        try:
            kwargs["validate"](output)
        except LLMOutputError as error:
            code = "llm_output_rejected:" + str(error)
            return {**base, "status": "held", "reasonCode": code, "errorClass": "output", "lastErrorCode": code,
                    "output": None, "responseId": None}
        return {**base, "status": "ok", "reasonCode": "llm_ok", "errorClass": None, "lastErrorCode": None,
                "output": output, "responseId": f"resp_{len(self.calls)}"}


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        self.validate = make_validator(["F1", "F2", "A1", "inv.T1.hints", "inv.T1.forwarding.passThroughRatio",
                                        "profile.receiver.flow.inCounterparties"],
                                       ["900:A"], final=False, alert_fact_ids=["A1"])

    def assert_rejects(self, output, code, validate=None):
        with self.assertRaises(LLMOutputError) as caught:
            (validate or self.validate)(output)
        self.assertEqual(str(caught.exception), code)

    def test_a_tool_that_was_not_offered_is_refused(self):
        validate = make_validator(["F1"], ["900:A"], final=False, tools=offered_tools(False))
        self.assert_rejects(step(tool("expand_account", "900:A")), "invalid_tool_call", validate)
        validate(step(tool("account_profile", "900:A")))

    def test_a_suspicious_counterparty_role_shows_how_the_account_ties_to_the_alert(self):
        def row(fact_id, value):
            return {"factId": fact_id, "value": value, "evidenceTxIds": ["X"], "source": "graph_tools"}
        facts = {r["factId"]: r for r in (row("inv.T2.forwarding.fastestForwardSeconds", 60),
                                          row("inv.T2.alertLink.sentToAlert", 0), row("inv.T2.alertLink.receivedFromAlert", 3),
                                          row("inv.T3.forwarding.fastestForwardSeconds", 60),
                                          row("inv.T3.alertLink.sentToAlert", 0), row("inv.T3.alertLink.receivedFromAlert", 0),
                                          row("inv.T4.continuedShare", "0.9"))}
        validate = make_validator(list(facts), ["900:A"], final=False, facts=facts)

        def judged(*fact_ids):
            return step(CONCLUDE, "suspicious", counterparty_role=("suspicious", list(fact_ids)))
        # The Judge held this: quick forwarding of some account, with nothing to say it is the alert's counterparty.
        self.assert_rejects(judged("inv.T2.forwarding.fastestForwardSeconds"), "counterparty_link_missing", validate)
        self.assert_rejects(judged("inv.T2.forwarding.fastestForwardSeconds", "inv.T2.alertLink.sentToAlert"),
                            "counterparty_link_missing", validate)   # a zero count is no tie
        validate(judged("inv.T2.forwarding.fastestForwardSeconds", "inv.T2.alertLink.receivedFromAlert"))
        # An account that never traded with the alert accounts cannot carry the item.
        self.assert_rejects(judged("inv.T3.forwarding.fastestForwardSeconds", "inv.T3.alertLink.receivedFromAlert"),
                            "counterparty_link_missing", validate)
        # A call without link facts (a trace) is not asked for one; benign needs no tie either.
        validate(judged("inv.T4.continuedShare"))
        validate(step(CONCLUDE, "no_suspicion", counterparty_role=("benign", ["inv.T3.forwarding.fastestForwardSeconds"])))

    def test_a_call_a_wider_earlier_call_already_covers_is_refused(self):
        def earlier(name, account="900:A", facts=(), **arguments):
            spec = {"find_cycles": ("accountKey", "hops", "windowHours"),
                    "trace_funds": ("accountKey", "direction", "hops", "windowHours")}[name]
            given = {"accountKey": account, **arguments}
            return {"callId": "T1", "tool": name, "arguments": {key: given[key] for key in spec},
                    "refused": None, "factIds": list(facts)}

        def check(previous, call, refused):
            validate = make_validator(["F1"], ["900:A", "900:B"], final=False, earlier_calls=[previous])
            if refused:
                self.assert_rejects(step(call), "covered_tool_call", validate)
            else:
                validate(step(call))
        wide_cycles = earlier("find_cycles", hops=4, windowHours=168)
        check(wide_cycles, tool("find_cycles", "900:A", hops=3, windowHours=168), True)
        check(wide_cycles, tool("find_cycles", "900:A", hops=4, windowHours=72), True)
        check(wide_cycles, tool("find_cycles", "900:A", hops=4, windowHours=168), False)   # identical: the repeat stop
        check(wide_cycles, tool("find_cycles", "900:B", hops=3, windowHours=168), False)   # another account
        check(earlier("find_cycles", hops=2, windowHours=168), tool("find_cycles", "900:A", hops=3, windowHours=168),
              False)   # wider than before: may find more
        check(earlier("find_cycles", hops=4, windowHours=168, facts=["inv.T1.cycleSearchTruncated"]),
              tool("find_cycles", "900:A", hops=3, windowHours=168), False)   # the wide search hit its cap
        wide_trace = earlier("trace_funds", direction="forward", hops=2, windowHours=168)
        check(wide_trace, tool("trace_funds", "900:A", direction="forward", hops=1, windowHours=168), True)
        check(wide_trace, tool("trace_funds", "900:A", direction="forward", hops=2, windowHours=24), False)   # new counts
        check(wide_trace, tool("trace_funds", "900:A", direction="backward", hops=1, windowHours=168), False)
        check({**wide_cycles, "refused": "unknown_account"}, tool("find_cycles", "900:A", hops=3, windowHours=168), False)

    def test_valid_tool_call_and_conclusion_pass(self):
        self.validate(step(tool("account_profile", "900:A")))
        self.validate(step(CONCLUDE, "no_suspicion", counterparty_role=("benign", ["F1"])))
        self.validate(step(CONCLUDE, "suspicious",
                           source_pattern=("suspicious", ["A1", "profile.receiver.flow.inCounterparties"])))

    def test_suspicion_needs_evidence_of_the_matching_kind(self):
        self.assert_rejects(step(CONCLUDE, "suspicious", counterparty_role=("suspicious", ["inv.T1.hints"])),
                            "suspicion_without_matching_evidence")
        self.validate(step(CONCLUDE, "suspicious", counterparty_role=(
            "suspicious", ["inv.T1.hints", "inv.T1.forwarding.passThroughRatio"])))

    def test_the_cited_value_must_show_the_suspicion(self):
        def check(item, fact, value, status="suspicious", source="graph_tools", others=()):
            rows = [{"factId": fact, "value": value, "source": source}, *others]
            validate = make_validator([row["factId"] for row in rows], ["900:A"], final=False,
                                      facts={row["factId"]: row for row in rows})
            conclusion = "suspicious" if status == "suspicious" else "undetermined"
            validate(step(CONCLUDE, conclusion, **{item: (status, [fact])}))

        cycle_rule = {"factId": "alert.F1.ruleId", "value": "CYCLE", "source": "alert_context"}
        fan_in_rule = {**cycle_rule, "value": "FAN_IN"}
        for item, fact, value in (
                ("circularity", "inv.T1.cycleCount", 0), ("onward_flow", "inv.T1.hop2Transactions", 0),
                ("onward_flow", "inv.T1.continuedShare", "0.0000"), ("onward_flow", "inv.T1.forwardedShare.Euro", "0"),
                ("source_pattern", "profile.receiver.flow.inCounterparties", 1),
                ("source_pattern", "inv.T1.hop1Counterparties", 1),
                ("source_pattern", "profile.receiver.timing.maxTxInBurstWindow", 1),
                ("amount_pattern", "profile.receiver.amounts.justBelowThresholdCount", 0),
                ("amount_pattern", "profile.receiver.amounts.similarAmountCounterparties", 1),
                ("repeat_cash", "profile.receiver.cash.inCount", 1),
                ("repeat_cash", "profile.receiver.cash.largestSameCounterpartyGroup", 1),
                ("counterparty_role", "profile.receiver.forwarding.fastestForwardSeconds", 600000)):
            with self.subTest(item=item, fact=fact):
                with self.assertRaisesRegex(LLMOutputError, "suspicion_contradicted_by_value"):
                    check(item, fact, value)
        check("circularity", "inv.T1.cycleCount", 1)
        check("onward_flow", "profile.receiver.forwarding.passThroughDelaySeconds", 0)   # at once is not "none"
        check("source_pattern", "profile.receiver.flow.inCounterparties", 2)
        check("repeat_cash", "profile.sender.cash.largestSameCounterpartyGroup", 4)
        check("counterparty_role", "profile.receiver.forwarding.fastestForwardSeconds", 180)   # within the hour
        for status in ("benign", "not_applicable"):
            with self.assertRaisesRegex(LLMOutputError, "known_cycle_denied"):
                check("circularity", "inv.T1.cycleCount", 2, status)
            with self.assertRaisesRegex(LLMOutputError, "known_cycle_denied"):
                check("circularity", "inv.T1.cycleCount", 0, status, others=[cycle_rule])
            check("circularity", "inv.T1.cycleCount", 0, status, others=[fan_in_rule])
            capped = {"factId": "inv.T1.cycleSearchTruncated", "value": True, "source": "graph_tools"}
            with self.assertRaisesRegex(LLMOutputError, "cycle_search_incomplete"):
                check("circularity", "inv.T1.cycleCount", 0, status, others=[capped])

    def test_tool_facts_count_only_for_what_the_call_looked_at(self):
        own, forward = "900:R", {"direction": "forward", "hops": 2, "windowHours": 168}

        def check(item, status, cited, calls, rows):
            scope = fact_scope([{"callId": f"T{n}", "arguments": call} for n, call in enumerate(calls, 1)],
                               ["900:S", own])
            rows = [{"factId": fact, "value": value, "source": "graph_tools"} for fact, value in rows]
            validate = make_validator([row["factId"] for row in rows], ["900:A"], final=False,
                                      facts={row["factId"]: row for row in rows}, scope=scope)
            conclusion = "suspicious" if status == "suspicious" else "undetermined"
            validate(step(CONCLUDE, conclusion, **{item: (status, [cited])}))

        share, cycles = [("inv.T1.continuedShare", "1.0000")], [("inv.T1.cycleCount", 1)]
        for item, call, rows in (
                ("onward_flow", {"accountKey": own, **forward, "direction": "backward"}, share),  # where it came from
                ("onward_flow", {"accountKey": "900:X", **forward}, share),                      # someone else's money
                ("circularity", {"accountKey": "900:X", "hops": 3, "windowHours": 168}, cycles),  # someone else's cycle
                ("repeat_cash", {"accountKey": "900:X"}, [("inv.T1.cash.inCount", 6)])):          # someone else's cash
            with self.subTest(item=item, call=call):
                with self.assertRaisesRegex(LLMOutputError, "suspicion_contradicted_by_value"):
                    check(item, "suspicious", rows[0][0], [call], rows)
        check("onward_flow", "suspicious", "inv.T1.continuedShare", [{"accountKey": own, **forward}], share)
        check("onward_flow", "suspicious", "inv.T1.forwarding.passThroughRatio", [{"accountKey": own}],
              [("inv.T1.forwarding.passThroughRatio", "0.9500")])   # a profile has no direction
        check("circularity", "suspicious", "inv.T1.cycleCount", [{"accountKey": "900:S", "hops": 3, "windowHours": 168}],
              cycles)
        check("repeat_cash", "suspicious", "inv.T1.cash.inCount", [{"accountKey": own}], [("inv.T1.cash.inCount", 6)])
        # A cycle elsewhere does not stop the alert's own accounts from being found free of cycles.
        check("circularity", "benign", "inv.T2.cycleCount",
              [{"accountKey": "900:X", "hops": 3, "windowHours": 168}, {"accountKey": own, "hops": 4, "windowHours": 168}],
              [("inv.T1.cycleCount", 2), ("inv.T2.cycleCount", 0)])

    def test_checked_status_must_cite_a_fact(self):
        self.assert_rejects(step(CONCLUDE, "undetermined", circularity=("benign", [])), "status_without_fact")
        self.assert_rejects(step(CONCLUDE, "undetermined", circularity=("benign", ["F9"])), "invalid_fact_reference")

    def test_rule_result_alone_cannot_confirm_suspicion(self):
        self.assert_rejects(step(CONCLUDE, "suspicious", source_pattern=("suspicious", ["A1"])),
                            "suspicion_from_alert_only")

    def test_conclusion_must_match_the_checklist(self):
        self.assert_rejects(step(CONCLUDE, "suspicious", circularity=("benign", ["F1"])),
                            "conclusion_contradicts_checklist")
        self.assert_rejects(step(CONCLUDE, "no_suspicion",
                                 onward_flow=("suspicious", ["inv.T1.forwarding.passThroughRatio"])),
                            "conclusion_contradicts_checklist")

    def test_checklist_must_cover_every_item_once(self):
        output = step(CONCLUDE, "undetermined")
        output["checklist"] = output["checklist"][1:]
        self.assert_rejects(output, "checklist_coverage")

    def test_tool_arguments_must_match_the_tool(self):
        self.assert_rejects(step(tool("account_profile", "900:A", hops=2)), "tool_arguments")
        self.assert_rejects(step(tool("trace_funds", "900:A", direction="forward", hops=3, windowHours=24)),
                            "tool_arguments")
        self.assert_rejects(step(tool("account_profile", "900:B")), "tool_arguments")

    def test_conclusion_and_tool_call_are_exclusive(self):
        self.assert_rejects(step(tool("account_profile", "900:A"), "undetermined"), "invalid_tool_call")
        self.assert_rejects(step(CONCLUDE, None), "invalid_conclusion")

    def test_final_step_cannot_call_a_tool(self):
        self.assert_rejects(step(tool("account_profile", "900:A")), "invalid_tool_call",
                            make_validator(["F1"], ["900:A"], final=True))


class SchemaTests(unittest.TestCase):
    def test_schema_is_strict_everywhere(self):
        def check(node):
            if isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertFalse(node["additionalProperties"])
                    self.assertEqual(sorted(node["required"]), sorted(node["properties"]))
                for value in node.values():
                    check(value)
            elif isinstance(node, list):
                for value in node:
                    check(value)
        check(response_schema(["F1"], ["900:A"], final=False))

    def test_expand_account_is_offered_only_with_a_transaction_store(self):
        self.assertEqual(set(offered_tools(True)), set(TOOL_SPECS))
        self.assertNotIn("expand_account", offered_tools(False))
        enum = response_schema(["F1"], ["900:A"], False, offered_tools(False))["properties"]["action"]["properties"]["tool"]["enum"]
        self.assertEqual(set(enum), {*offered_tools(False), None})

    def test_final_schema_only_allows_conclude(self):
        schema = response_schema(["F1"], ["900:A"], final=True)
        self.assertEqual(schema["properties"]["action"]["properties"]["type"]["enum"], ["conclude"])


RESOLVED_BENIGN = {"onward_flow": ("benign", ["F1"]), "source_pattern": ("benign", ["F2"]),
                   "circularity": ("not_applicable", ["F3"]), "counterparty_role": ("benign", ["F4"]),
                   "amount_pattern": ("not_applicable", ["F5"]), "repeat_cash": ("benign", ["F6"])}


class LoopDecisionTests(unittest.TestCase):
    def investigation(self, *decisions, refused=None):
        calls = [{"callId": f"T{n}", "refused": None} for n, d in enumerate(decisions, 1)
                 if d["action"]["type"] == "call_tool"]
        if refused and calls:
            calls[-1]["refused"] = refused
        return {"decisions": list(decisions), "toolCalls": calls}

    def decide(self, *decisions):
        return loop_decide(self.investigation(*decisions), make_budget(now=0), now=0)

    def test_checklist_outcomes_follow_the_ppt_stop_conditions(self):
        self.assertIsNone(checklist_outcome(checklist(onward_flow=("benign", ["F1"]))))
        self.assertEqual(checklist_outcome(checklist(**RESOLVED_BENIGN)), "benign")
        two = {**RESOLVED_BENIGN, "onward_flow": ("suspicious", ["F1"]), "amount_pattern": ("suspicious", ["F5"])}
        self.assertEqual(checklist_outcome(checklist(**two)), "typology")
        one = {**RESOLVED_BENIGN, "onward_flow": ("suspicious", ["F1"])}
        self.assertEqual(checklist_outcome(checklist(**one)), "mixed")
        lone_benign = {item: ("not_applicable", ["F1"]) for item in CHECKLIST}
        lone_benign["source_pattern"] = ("benign", ["F2"])
        self.assertEqual(checklist_outcome(checklist(**lone_benign)), "mixed")

    def test_model_conclusion_is_not_trusted_without_a_complete_checklist(self):
        incomplete = self.decide(step(CONCLUDE, "no_suspicion", amount_pattern=("benign", ["F1"]),
                                      circularity=("benign", ["F2"])))
        self.assertEqual(incomplete[:2], ("human_review", "checklist_incomplete"))
        mixed = self.decide(step(CONCLUDE, "suspicious", **{**RESOLVED_BENIGN, "onward_flow": ("suspicious", ["F1"])}))
        self.assertEqual(mixed[:2], ("human_review", "checklist_mixed"))

    def test_a_complete_checklist_never_cuts_off_an_investigator_that_wants_to_look_further(self):
        continuing = self.decide(step(tool("account_profile", "900:A"), **RESOLVED_BENIGN))
        self.assertEqual(continuing[:2], ("investigate", "continue_investigation"))

    def test_benign_review_evidence_requires_an_investigation_and_model_conclusion(self):
        closing = self.decide(step(tool("account_profile", "900:A")), step(CONCLUDE, "no_suspicion", **RESOLVED_BENIGN))
        self.assertEqual(closing[:2], ("human_review", "no_suspicion_requires_review"))
        self.assertEqual(closing[2]["benignBasisFactIds"], ["F1", "F2", "F4", "F6"])
        unsure = self.decide(step(tool("account_profile", "900:A")), step(CONCLUDE, "undetermined", **RESOLVED_BENIGN))
        self.assertEqual(unsure[:2], ("human_review", "closure_not_confirmed"))
        hasty = self.decide(step(CONCLUDE, "no_suspicion", **RESOLVED_BENIGN))
        self.assertEqual(hasty[:2], ("human_review", "closure_without_investigation"))

    def test_unconfirmed_items_not_shrinking_over_two_tool_steps_is_no_progress(self):
        calls = [step(tool("account_profile", f"900:{name}")) for name in "ABC"]
        self.assertEqual(self.decide(*calls)[:2], ("human_review", "unconfirmed_not_decreasing"))

    def test_a_complete_checklist_is_never_a_stall(self):
        calls = [step(tool("account_profile", f"900:{name}"), **RESOLVED_BENIGN) for name in "ABC"]
        self.assertEqual(self.decide(*calls)[:2], ("investigate", "continue_investigation"))

    def test_deadline_stops_the_loop(self):
        budget = make_budget(now=0)
        decision = loop_decide(self.investigation(step(tool("account_profile", "900:A"))), budget,
                               now=budget["deadlineAt"])
        self.assertEqual(decision[:2], ("human_review", "deadline_exceeded"))


@unittest.skipUnless(HAS_LANGGRAPH, "langgraph not installed")
class InvestigationLoopTests(unittest.TestCase):
    def run_loop(self, name, risk, llm, budget=None):
        from investigation_graph import run_investigation
        return run_investigation(SCENARIOS[name](), budget, risk_source=FixedRisk(risk), gate_config=GATE,
                                 llm_client=llm)

    def nodes(self, result):
        return [row["node"] for row in result["trace"]]

    def test_the_model_sees_expand_account_only_when_a_store_is_attached(self):
        from investigation_graph import run_investigation
        for source, offered in ((None, False), (NoExpansionSource(), True)):
            llm = FakeLLM(step(CONCLUDE, "no_suspicion", **RESOLVED_BENIGN))
            run_investigation(SCENARIOS["normal_merchant"](), risk_source=FixedRisk(0.9), gate_config=GATE,
                              llm_client=llm, graph_source=source)
            request = llm.calls[0]
            self.assertEqual("expand_account" in request["payload"]["tools"], offered)
            self.assertEqual("expand_account" in request["schema"]["properties"]["action"]["properties"]["tool"]["enum"],
                             offered)

    def test_confirmed_suspicion_hands_over_to_typology(self):
        suspicious = {"source_pattern": ("suspicious", ["inv.T1.hop1Counterparties"]),
                      "amount_pattern": ("suspicious", ["profile.receiver.amounts.justBelowThresholdCount"]),
                      "onward_flow": ("benign", ["profile.receiver.flow.outCount"]),
                      "circularity": ("not_applicable", ["inv.T1.hop1Transactions"]),
                      "counterparty_role": ("not_applicable", ["profile.sender.flow.outCount"]),
                      # Four cash deposits from four senders reached the mule earlier in the window.
                      "repeat_cash": ("suspicious", ["profile.receiver.cash.inCount"])}
        llm = FakeLLM(step(tool("trace_funds", "900:FANIN-MULE", direction="backward", hops=2, windowHours=168)),
                      step(CONCLUDE, "suspicious", **suspicious))
        result = self.run_loop("fan_in_mule", 0.2, llm)
        self.assertEqual((result["status"], result["route"]), ("running", "typology"))
        self.assertEqual(self.nodes(result), ["alert_context", "basic_profile", "evidence_check", "investigator",
                                              "graph_tools", "evidence_check", "investigator", "evidence_check"])
        self.assertEqual(result["gate"]["loop"]["suspiciousItems"], ["source_pattern", "amount_pattern", "repeat_cash"])
        self.assertEqual((result["budget"]["llmCalls"], result["budget"]["iterations"]), (2, 1))
        second = llm.calls[1]
        self.assertIn("inv.T1.hop1Counterparties", {row["factId"] for row in second["payload"]["facts"]})
        self.assertEqual(second["payload"]["toolHistory"][0]["tool"], "trace_funds")

    def test_normal_explanations_keep_the_alert_in_human_review_with_their_facts(self):
        benign = {"onward_flow": ("benign", ["inv.T1.flow.outCount"]),
                  "source_pattern": ("benign", ["inv.T1.flow.topInCounterpartyShare"]),
                  "circularity": ("not_applicable", ["inv.T1.flow.outCount"]),
                  "counterparty_role": ("benign", ["inv.T1.hints"]),
                  "amount_pattern": ("benign", ["inv.T1.amounts.justBelowThresholdCount"]),
                  "repeat_cash": ("benign", ["inv.T1.cash.inCount"])}
        llm = FakeLLM(step(tool("account_profile", "900:SHOP-STORE")), step(CONCLUDE, "no_suspicion", **benign))
        result = self.run_loop("normal_merchant", 0.9, llm)
        self.assertEqual((result["status"], result["reasonCodes"]), ("held", ["no_suspicion_requires_review"]))
        self.assertEqual(result["hold"]["category"], "review_required")
        self.assertIs(result["humanReviewRequired"], True)
        self.assertEqual(result["gate"]["loop"]["benignBasisFactIds"],
                         ["inv.T1.amounts.justBelowThresholdCount", "inv.T1.cash.inCount", "inv.T1.flow.outCount",
                          "inv.T1.flow.topInCounterpartyShare", "inv.T1.hints"])

    def test_repeated_tool_call_is_no_progress(self):
        same = tool("account_profile", "900:SHOP-STORE")
        result = self.run_loop("normal_merchant", 0.9, FakeLLM(step(same), step(same)))
        self.assertEqual((result["status"], result["hold"]["category"], result["hold"]["reasonCode"]),
                         ("held", "no_progress", "repeated_tool_call"))
        self.assertEqual(result["investigation"]["toolCalls"][-1]["refused"], "repeated_call")

    def test_a_stalled_checklist_stops_before_the_tool_that_no_decision_would_read(self):
        # Three decisions with nothing confirmed: the third was made after two tool results changed
        # nothing, so its tool request is not run; the run records which tool it skipped.
        calls = [step(tool("account_profile", f"900:SHOP-{name}")) for name in ("STORE", "C1", "C2")]
        result = self.run_loop("normal_merchant", 0.9, FakeLLM(*calls))
        self.assertEqual((result["hold"]["category"], result["hold"]["reasonCode"]),
                         ("no_progress", "unconfirmed_not_decreasing"))
        self.assertEqual([call["callId"] for call in result["investigation"]["toolCalls"]], ["T1", "T2"])
        self.assertIsNone(result["investigation"]["pendingAction"])
        self.assertEqual(result["gate"]["loop"]["skippedTool"], "account_profile")
        self.assertEqual((result["budget"]["llmCalls"], result["budget"]["iterations"]), (3, 2))
        self.assertEqual(self.nodes(result)[-3:], ["investigator", "evidence_check", "human_review"])

    def test_after_the_last_tool_call_the_model_may_only_conclude(self):
        llm = FakeLLM(step(tool("account_profile", "900:SHOP-STORE")), step(CONCLUDE, "undetermined"))
        result = self.run_loop("normal_merchant", 0.9, llm, budget={"maxIterations": 1})
        self.assertEqual(llm.calls[1]["schema"]["properties"]["action"]["properties"]["type"]["enum"], ["conclude"])
        self.assertEqual((result["hold"]["category"], result["hold"]["reasonCode"]),
                         ("evidence_insufficient", "checklist_incomplete"))

    def test_model_failure_and_invalid_citation_are_model_failures(self):
        failed = self.run_loop("normal_merchant", 0.9, FakeLLM("transient_failure"))
        self.assertEqual((failed["status"], failed["hold"]["category"]), ("held", "model_failure"))
        bad = self.run_loop("normal_merchant", 0.9,
                            FakeLLM(step(CONCLUDE, "no_suspicion", amount_pattern=("benign", ["inv.T9.unknown"]))))
        self.assertEqual(bad["hold"]["reasonCode"], "llm_output_rejected:invalid_fact_reference")

    def test_reserved_calls_stop_the_investigation_before_any_call(self):
        llm = FakeLLM()
        result = self.run_loop("normal_merchant", 0.9, llm, budget={"maxLlmCalls": 2})
        self.assertEqual((result["hold"]["category"], llm.calls), ("budget_exceeded", []))

    def test_payload_never_carries_labels_and_lists_allowed_accounts(self):
        llm = FakeLLM(step(CONCLUDE, "undetermined"))
        self.run_loop("fan_in_mule", 0.2, llm)
        payload = llm.calls[0]["payload"]
        self.assertNotIn("isLaundering", str(payload))
        self.assertEqual(payload["accounts"][0]["role"], "sender")
        self.assertEqual(payload["remainingToolCalls"], 3)


if __name__ == "__main__":
    unittest.main()
