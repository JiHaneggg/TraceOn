"""Checklist and typology reach the draft, the Judge and the reviewer through verifiable IDs.

Real graph tools, real rag-service tools and real source snapshots on the synthetic corpus;
only the model is scripted. Skipped without langgraph.
"""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from support import HAS_LANGGRAPH, load_alert, repeat_deposit_alert

import _paths  # noqa: F401
from agent_workflow_demo import fixture_tools
from alert_context import alert_context
from basic_profile import make_basic_profile
from corpus import canonical, digest
from evidence_replay import replay
from investigation_section import (FORBIDDEN, INTERPRETATIONS, LOOP_NOTES, NO_CUSTOMER_DATA, NOTICE, TRUNCATED, UNFINISHED,
                                   build_section, compose, fact_label, render, seal, verify_section)
from investigation_state import initial_state
from investigator import CHECKLIST, SCHEMA_NAME, make_graph_tools, new_investigation
from judge_evidence import (OWN_DOCUMENTS, OWN_FACTS, extend_judge_input, own_evidence_downgrades, section_items,
                            share_sections)
from llm_client import LLMOutputError
from synthetic_graphs import SCENARIOS

RATIONALE = "모델이 자유롭게 쓴 문장"
CONCLUDE = {"type": "conclude", "tool": None, "accountKey": None, "direction": None, "hops": None, "windowHours": None}


def call_tool(tool, account, **arguments):
    return {"type": "call_tool", "tool": tool, "accountKey": account, "direction": None, "hops": None,
            "windowHours": None, **arguments}


def answer(action, statuses=None, conclusion=None):
    statuses = statuses or {}
    rows = [{"itemId": item, "status": statuses.get(item, ("unconfirmed", []))[0],
             "factIds": statuses.get(item, ("unconfirmed", []))[1]} for item in CHECKLIST]
    return {"checklist": rows, "action": action, "conclusion": conclusion, "rationale": RATIONALE}


class Model:
    """Scripted model; every answer goes through the caller's own validator, like LLMClient."""
    model = "scripted"

    def __init__(self, steps, typology=None, verdicts=None, cite=None):
        self.steps, self.typology, self.verdicts, self.cite = list(steps), typology, verdicts or {}, cite or {}
        self.payloads = {}

    def call(self, *, name, payload, validate, **kwargs):
        self.payloads.setdefault(name, []).append(deepcopy(payload))
        if name == SCHEMA_NAME:
            step = self.steps.pop(0)
            output = step(payload) if callable(step) else step
        elif name == "typology":
            output = self.typology(payload) if callable(self.typology) else self.typology
        else:
            output = {"items": [self.judge(item, payload) for item in payload["items"]]}
        base = {"name": name, "latencyMs": 5, "model": self.model, "callsUsed": 1, "costUsd": 0.001,
                "responseId": f"resp_{name}",
                "usage": {"inputTokens": 10, "outputTokens": 3}, "attempts": [{"responseId": "resp"}]}
        failure = None if output is not None else "llm_http_503"
        if failure is None:
            try:
                validate(output)
            except LLMOutputError as error:
                failure = "llm_output_rejected:" + str(error)
        if failure:
            return {**base, "status": "held", "reasonCode": failure, "errorClass": "output", "lastErrorCode": failure,
                    "output": None}
        return {**base, "status": "ok", "reasonCode": "llm_ok", "output": output}

    def judge(self, item, payload):
        row = {"itemId": item["itemId"], "verdict": self.verdicts.get(item["itemId"], "supported"),
               "factIds": item.get("factIds", payload["facts"][:1] and [payload["facts"][0]["factId"]])[:2],
               "chunkIds": item.get("chunkIds", [payload["sources"][0]["chunkId"]]), "reason": "근거를 확인했다."}
        return {**row, **self.cite.get(item["itemId"], {})}


def find_cycles(payload):
    receiver = next(row["accountKey"] for row in payload["accounts"] if row["role"] == "receiver")
    return answer(call_tool("find_cycles", receiver, hops=3, windowHours=168))


def suspicious(payload):
    cycle = next(row["factId"] for row in payload["facts"] if row["factId"].endswith(".cycleCount"))
    return answer(CONCLUDE, {
        "circularity": ("suspicious", [cycle, "alert.F1.ruleId"]),
        "onward_flow": ("suspicious", ["profile.sender.forwarding.passThroughRatio"]),
        "source_pattern": ("benign", ["profile.receiver.flow.inCounterparties"]),
        "counterparty_role": ("not_applicable", ["profile.sender.flow.outCount"]),
        "amount_pattern": ("benign", ["profile.receiver.amounts.justBelowThresholdCount"]),
        "repeat_cash": ("benign", ["profile.receiver.cash.inCount"])}, "suspicious")


def cycle_hypothesis(payload):
    return {"choice": "cycle", "factIds": [payload["facts"][0]["factId"]], "chunkIds": [payload["sources"][0]["chunkId"]]}


NO_SUSPICION = {"onward_flow": ("benign", ["profile.receiver.flow.outCount"]),
                "source_pattern": ("benign", ["profile.receiver.flow.topInCounterpartyShare"]),
                "circularity": ("not_applicable", ["profile.receiver.flow.outCount"]),
                "counterparty_role": ("benign", ["inv.T1.hints"]),
                "amount_pattern": ("benign", ["profile.receiver.amounts.justBelowThresholdCount"]),
                "repeat_cash": ("benign", ["profile.receiver.cash.inCount"])}


class HighRisk:
    def score(self, alert, context=None):
        return {"status": "computed", "score": 0.99}


def profile_first(payload):
    return answer(call_tool("account_profile", payload["accounts"][0]["accountKey"]))


@unittest.skipUnless(HAS_LANGGRAPH, "langgraph not installed")
class HandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.tools, _ = fixture_tools(Path(temporary.name) / "rag")

    def run_flow(self, alert, model, *, tools=None, **options):
        from investigation_graph import run_investigation
        return run_investigation(alert, llm_client=model, call_tool=tools or self.tools.call, judge_enabled=True, **options)

    def suspicious_run(self, **options):
        model = Model([find_cycles, suspicious], cycle_hypothesis, **options)
        return self.run_flow(load_alert("cycle"), model), model

    def check_packet(self, result):
        packet = result["reviewPacket"]
        self.assertEqual(packet["packetSha256"],
                         digest(canonical({key: value for key, value in packet.items() if key != "packetSha256"})))
        self.assertIs(packet["humanReviewRequired"], True)
        self.assertIs(packet["readyForSubmission"], False)
        json.dumps(packet, allow_nan=False)
        return packet

    def test_every_id_in_the_draft_judge_and_packet_resolves_to_the_same_transactions(self):
        result, model = self.suspicious_run()
        self.assertEqual((result["status"], result["judge"]["status"]), ("completed", "passed"))
        section, graph = result["investigationSection"], result["alert"]["graph"]
        facts = replay(result["alert"], result["investigation"])["facts"]
        known = {edge["txId"] for edge in graph["edges"]}
        rows = {row["factId"]: row for row in section["evidence"]}
        self.assertEqual({fact for line in section["lines"] for fact in line["factIds"]}, set(rows))
        for fact_id, row in rows.items():
            self.assertEqual(row, facts[fact_id])
            self.assertLessEqual(set(row["evidenceTxIds"]), known)
        self.assertTrue(result["sectionVerification"]["valid"])
        self.assertTrue(result["sectionVerification"]["sourceSnapshotsChecked"])
        # Checklist and hypothesis are in the section with exactly the IDs the models cited.
        lines = {line["itemId"]: line for line in section["lines"] if "itemId" in line}
        for row in result["investigation"]["decisions"][-1]["checklist"]:
            self.assertEqual((lines[row["itemId"]]["status"], lines[row["itemId"]]["factIds"]), (row["status"], row["factIds"]))
        hypothesis = next(line for line in section["lines"] if line["kind"] == "hypothesis")
        self.assertEqual((hypothesis["choice"], hypothesis["factIds"], hypothesis["chunkIds"]),
                         tuple(result["typology"][key] for key in ("choice", "factIds", "chunkIds")))
        # ... and reach the Judge as items with the same IDs, the fact values and the checked passage.
        payload = model.payloads["investigation_report_judge"][0]
        items = {item["itemId"]: item for item in payload["items"]}
        self.assertEqual({key for key in items if key.startswith(("investigation:", "typology:"))},
                         {"investigation:circularity", "investigation:onward_flow", "investigation:source_pattern",
                          "investigation:amount_pattern", "investigation:repeat_cash", "typology:cycle"})
        self.assertEqual(items["investigation:circularity"]["factIds"], lines["circularity"]["factIds"])
        self.assertLessEqual(set(items["typology:cycle"]["chunkIds"]), {row["chunkId"] for row in payload["sources"]})
        # The model is told the citation rule that own_evidence_downgrades enforces, on each section item.
        self.assertTrue(items["typology:cycle"]["question"].endswith(OWN_DOCUMENTS))
        self.assertTrue(all(item["question"].endswith(OWN_FACTS) for key, item in items.items()
                            if key.startswith("investigation:")))
        self.assertFalse(any(item["question"].endswith((OWN_FACTS, OWN_DOCUMENTS)) for key, item in items.items()
                             if not key.startswith(("investigation:", "typology:"))))
        given = {row["factId"]: row for row in payload["facts"]}
        self.assertEqual(given["inv.T1.cycleCount"]["value"], facts["inv.T1.cycleCount"]["value"])
        self.assertLessEqual({tx for row in payload["facts"] for tx in row["evidenceTxIds"]},
                             {row["txId"] for row in payload["transactions"]})
        # The Judge's answer names the transactions, and the parts are kept apart.
        judged = {item["itemId"]: item for item in result["judge"]["items"]}
        self.assertTrue(judged["investigation:circularity"]["evidenceTxIds"])
        self.assertLessEqual({tx for item in judged.values() for tx in item["evidenceTxIds"]}, known)
        self.assertEqual({name: part["status"] for name, part in result["judge"]["parts"].items()},
                         {"draft": "passed", "investigation": "passed"})
        self.assertEqual(result["judge"]["inputSha256"], digest(canonical(payload)))
        packet = self.check_packet(result)
        self.assertEqual(packet["investigationSection"], section)
        self.assertEqual(packet["judge"]["sectionSha256"], section["sectionSha256"])
        self.assertEqual({section["identity"][key] for key in ("contextId", "corpusSha256", "graphSha256")},
                         {packet["report"][key] for key in ("contextId", "corpusSha256", "graphSha256")})
        self.assertEqual(packet["allowedDecisions"], ["approved", "revision_requested", "rejected"])
        self.assertEqual(result["budget"]["llmCalls"], 4)   # two steps, typology, one Judge call for both parts
        self.assertEqual(result["judge"]["downgradedItems"], [])
        # Every LLM node call is in the packet with its attempts, and the run's duration.
        self.assertEqual([row["name"] for row in packet["run"]["llmCalls"]],
                         ["traceon_investigation_step", "traceon_investigation_step", "typology",
                          "investigation_report_judge"])
        self.assertEqual(sum(row["callsUsed"] for row in packet["run"]["llmCalls"]), packet["cost"]["llmCalls"])
        self.assertGreaterEqual(packet["run"]["durationSeconds"], 0)

    def test_rag_draft_is_unchanged_and_still_verifies_on_its_own(self):
        result, _ = self.suspicious_run()
        alert = result["alert"]
        plain = self.tools.call("prepare_review_report", {key: alert[key] for key in ("graph", "ruleResult", "query")})
        self.assertEqual(result["report"], plain["report"])
        self.assertIs(result["verification"]["valid"], True)

    def test_model_wording_never_enters_the_draft_the_section_or_the_judge(self):
        result, model = self.suspicious_run()
        for part in (result["report"], result["investigationSection"], result["judge"],
                     model.payloads["investigation_report_judge"]):
            self.assertNotIn(RATIONALE, canonical(part))
        notes = result["reviewPacket"]["investigation"]["unverifiedModelNotes"]
        self.assertEqual({row["rationale"] for row in notes}, {RATIONALE})

    def test_unsupported_investigation_item_holds_the_run_without_blaming_the_draft(self):
        result, _ = self.suspicious_run(verdicts={"investigation:onward_flow": "insufficient"})
        self.assertEqual((result["status"], result["hold"]["reasonCode"]), ("held", "judge_insufficient_evidence"))
        self.assertEqual({name: part["status"] for name, part in result["judge"]["parts"].items()},
                         {"draft": "passed", "investigation": "held"})
        packet = self.check_packet(result)
        self.assertIsNotNone(packet["report"])
        self.assertIsNotNone(packet["investigationSection"])
        # A held Judge has not cleared the draft: nothing to approve yet.
        self.assertEqual(packet["allowedDecisions"], ["revision_requested", "rejected"])

    def test_a_judge_that_failed_leaves_nothing_to_approve(self):
        model = Model([find_cycles, suspicious], cycle_hypothesis)
        model.judge = lambda item, payload: None   # every Judge answer is rejected
        result = self.run_flow(load_alert("cycle"), model)
        self.assertEqual((result["hold"]["node"], result["hold"]["category"]), ("report_judge", "model_failure"))
        self.assertIs(result["verification"]["valid"], True)
        self.assertEqual(self.check_packet(result)["allowedDecisions"], ["revision_requested", "rejected"])

    def test_contradicted_hypothesis_rejects_the_run_and_cannot_be_approved(self):
        result, _ = self.suspicious_run(verdicts={"typology:cycle": "contradicted"})
        self.assertEqual((result["status"], result["reasonCodes"]), ("rejected", ["judge_contradicted"]))
        self.assertEqual(self.check_packet(result)["allowedDecisions"], ["revision_requested", "rejected"])

    def test_judge_cannot_support_an_item_with_some_other_items_evidence(self):
        # That item alone counts as insufficient; the draft's verdicts and the call are kept.
        for item, cite, code in (
                ("investigation:onward_flow", {"factIds": ["target.amountPaid"]}, "section_fact_not_cited"),
                ("typology:cycle", {"chunkIds": []}, "hypothesis_document_not_cited")):
            with self.subTest(item):
                result, _ = self.suspicious_run(cite={item: cite})
                self.assertEqual((result["hold"]["category"], result["hold"]["reasonCode"]),
                                 ("evidence_insufficient", "judge_insufficient_evidence"))
                self.assertEqual(result["hold"]["downgradedItems"], [item])
                self.assertEqual({name: part["status"] for name, part in result["judge"]["parts"].items()},
                                 {"draft": "passed", "investigation": "held"})
                judged = {row["itemId"]: row for row in result["judge"]["items"]}
                self.assertEqual({key: judged[item][key] for key in ("verdict", "modelVerdict", "codeCheck")},
                                 {"verdict": "insufficient", "modelVerdict": "supported", "codeCheck": code})
                self.assertNotIn("modelVerdict", judged["investigation:circularity"])
                self.assertEqual(result["budget"]["llmCalls"], 4)   # no retry spent on it
                self.assertEqual(self.check_packet(result)["allowedDecisions"], ["revision_requested", "rejected"])

    def test_hypothesis_passage_without_its_original_is_not_judged(self):
        def tools(name, arguments):
            result = self.tools.call(name, arguments)
            if name == "get_citation":
                result["sourceVerification"]["status"] = "index_only"
            return result

        model = Model([find_cycles, suspicious], cycle_hypothesis)
        result = self.run_flow(load_alert("cycle"), model, tools=tools)
        self.assertIs(result["sectionVerification"]["sourceSnapshotsChecked"], False)
        self.assertEqual(result["hold"]["reasonCode"], "judge_evidence_unavailable")
        self.assertNotIn("investigation_report_judge", model.payloads)

    def test_changed_document_text_rejects_the_section(self):
        def tools(name, arguments):
            result = self.tools.call(name, arguments)
            if name == "get_citation":
                result["citation"]["text"] += " 덧붙인 문장"
            return result

        result = self.run_flow(load_alert("cycle"), Model([find_cycles, suspicious], cycle_hypothesis), tools=tools)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("investigation_section_invalid", result["reasonCodes"])

    def test_no_suspicion_stays_in_human_review_with_everything_that_was_checked(self):
        model = Model([profile_first, answer(CONCLUDE, NO_SUSPICION, "no_suspicion")])
        result = self.run_flow(SCENARIOS["normal_merchant"](), model, risk_source=HighRisk())
        self.assertEqual((result["status"], result["reasonCodes"]), ("held", ["no_suspicion_requires_review"]))
        self.assertIs(result["humanReviewRequired"], True)
        packet = self.check_packet(result)
        self.assertIs(packet["sectionVerification"]["valid"], True)
        lines = packet["investigationSection"]["lines"]
        self.assertEqual({line["itemId"] for line in lines if line.get("status") == "benign"},
                         {"onward_flow", "source_pattern", "counterparty_role", "amount_pattern", "repeat_cash"})
        self.assertTrue(all(line["factIds"] for line in lines if line.get("status") == "benign"))
        texts = [line["text"] for line in lines if line["section"] == "review"]
        self.assertIn(LOOP_NOTES["no_suspicion_requires_review"], texts)
        self.assertIn(NO_CUSTOMER_DATA, texts)
        self.assertEqual((packet["report"], packet["typology"], packet["judge"]), (None, None, None))
        self.assertEqual(packet["allowedDecisions"], ["revision_requested", "rejected"])
        self.assertEqual(packet["priority"]["checklistSuspiciousCount"], 0)

    def test_a_held_run_gets_a_cited_hypothesis_for_the_reviewer_and_stays_held(self):
        def other(payload):
            shape = next(fact for fact in payload["facts"] if fact["factId"].startswith("profile."))
            return {"choice": "other", "factIds": [shape["factId"]], "chunkIds": [payload["sources"][0]["chunkId"]]}

        model = Model([profile_first, answer(CONCLUDE, NO_SUSPICION, "no_suspicion")], other)
        result = self.run_flow(SCENARIOS["normal_merchant"](), model, risk_source=HighRisk())
        self.assertEqual((result["status"], result["reasonCodes"]), ("held", ["no_suspicion_requires_review"]))
        self.assertEqual(result["hold"]["reasonCode"], "no_suspicion_requires_review")
        self.assertEqual([row["outcome"] for row in result["trace"] if row["node"] == "typology"], ["hint"])
        packet = self.check_packet(result)
        self.assertEqual(packet["typology"]["choice"], "other")
        self.assertEqual((packet["report"], packet["judge"]), (None, None))
        self.assertNotIn("investigation_report_judge", model.payloads)
        self.assertEqual(packet["allowedDecisions"], ["revision_requested", "rejected"])
        self.assertIs(packet["sectionVerification"]["valid"], True)
        line = next(line for line in packet["investigationSection"]["lines"] if line["kind"] == "hypothesis")
        self.assertIn("(other)", line["text"])
        self.assertEqual(packet["identity"]["contextId"], result["context"]["contextId"])

    def test_a_failed_or_uncertain_hint_leaves_the_held_run_as_it_was(self):
        for typology, outcome in ((None, "hint_failed"),
                                  ({"choice": "uncertain", "factIds": [], "chunkIds": []}, "hint_uncertain")):
            with self.subTest(outcome=outcome):
                model = Model([profile_first, answer(CONCLUDE, NO_SUSPICION, "no_suspicion")], typology)
                result = self.run_flow(SCENARIOS["normal_merchant"](), model, risk_source=HighRisk())
                self.assertEqual(result["hold"]["reasonCode"], "no_suspicion_requires_review")
                self.assertEqual([row["outcome"] for row in result["trace"] if row["node"] == "typology"], [outcome])
                packet = self.check_packet(result)
                self.assertIsNone(packet["typology"])
                self.assertEqual(packet["run"]["llmCalls"][-1]["name"], "typology")   # the call is still counted

    def test_no_hint_when_the_model_or_the_budget_cannot_take_another_call(self):
        from investigation_steps import hint_skip
        budget = {"llmCalls": 3, "maxLlmCalls": 8, "deadlineAt": float("inf")}
        self.assertIsNone(hint_skip({"budget": budget, "hold": {"category": "review_required"}}))
        self.assertEqual(hint_skip({"budget": {**budget, "llmCalls": 8}, "hold": {}}), "llm_budget_exhausted")
        self.assertEqual(hint_skip({"budget": {**budget, "deadlineAt": 0.0}, "hold": {}}), "deadline_exceeded")
        for held in ({"errorClass": "quota"}, {"errorClass": "deadline"}, {"category": "budget_exceeded"}):
            self.assertEqual(hint_skip({"budget": budget, "hold": held}), "model_or_budget_unavailable")

    def test_repeat_deposit_candidate_reaches_draft_judge_and_reviewer_with_its_four_transactions(self):
        def step(payload):
            return answer(CONCLUDE, {
                "source_pattern": ("benign", ["profile.receiver.flow.inCounterparties"]),
                "onward_flow": ("suspicious", ["alert.signal.repeatCashDeposit.transactionCount",
                                               "inv.T1.hop2Transactions"]),
                "circularity": ("benign", ["profile.receiver.flow.outCount"]),
                "counterparty_role": ("not_applicable", ["profile.receiver.flow.inCount"]),
                "amount_pattern": ("suspicious", ["profile.receiver.amounts.largestSimilarAmountGroup"]),
                "repeat_cash": ("suspicious", ["alert.signal.repeatCashDeposit.transactionCount",
                                               "profile.receiver.cash.largestSameCounterpartyGroup"])}, "suspicious")

        trace = lambda payload: answer(call_tool(  # noqa: E731
            "trace_funds", "910:DEMO0A", direction="forward", hops=2, windowHours=168))
        other = lambda payload: {"choice": "other", "factIds": ["alert.signal.repeatCashDeposit.transactionCount"],  # noqa: E731
                                 "chunkIds": [payload["sources"][0]["chunkId"]]}
        model = Model([trace, step], other)
        result = self.run_flow(repeat_deposit_alert(forwarded=True), model)
        self.assertEqual((result["status"], result["gate"]["reasonCode"]), ("completed", "auxiliary_review_signal"))
        four = repeat_deposit_alert()["graph"]["meta"]["repeatCashDeposit"]["evidenceTxIds"]
        packet = self.check_packet(result)
        row = next(row for row in packet["investigationSection"]["evidence"]
                   if row["factId"] == "alert.signal.repeatCashDeposit.transactionCount")
        self.assertEqual((row["value"], row["evidenceTxIds"]), (4, four))
        judged = {item["itemId"]: item for item in packet["judge"]["items"]}
        self.assertEqual(judged["typology:other"]["evidenceTxIds"], sorted(four))
        self.assertIn("보조 검토 신호", packet["investigationSection"]["markdown"])
        self.assertEqual(packet["priority"]["reviewSignals"], ["repeatCashDeposit"])

    def test_repeat_cash_hypothesis_rests_on_the_signal_or_the_confirmed_cash_facts(self):
        cash_fact, signal_fact = "profile.receiver.cash.largestSameCounterpartyGroup", "alert.signal.repeatCashDeposit.transactionCount"

        def step(payload):
            return answer(CONCLUDE, {
                "source_pattern": ("benign", ["profile.receiver.flow.inCounterparties"]),
                "onward_flow": ("suspicious", ["inv.T1.hop2Transactions"]),
                "circularity": ("benign", ["profile.receiver.flow.outCount"]),
                "counterparty_role": ("not_applicable", ["profile.receiver.flow.inCount"]),
                "amount_pattern": ("benign", ["profile.receiver.amounts.justBelowThresholdCount"]),
                # The cash count of 0 shows nothing; only the four deposits from one sender do.
                "repeat_cash": ("suspicious", [cash_fact, "profile.receiver.cash.outCount"])}, "suspicious")

        trace = lambda payload: answer(call_tool(  # noqa: E731
            "trace_funds", "910:DEMO0A", direction="forward", hops=2, windowHours=168))
        hypothesis = lambda payload: {"choice": "repeat_cash", "factIds": [cash_fact],  # noqa: E731
                                      "chunkIds": [payload["sources"][0]["chunkId"]]}
        model = Model([trace, step], hypothesis)
        result = self.run_flow(repeat_deposit_alert(forwarded=True), model)
        self.assertEqual(model.payloads["typology"][0]["observedPatterns"],
                         {signal_fact: "repeat_cash", cash_fact: "repeat_cash"})
        self.assertEqual(result["status"], "completed")
        packet = self.check_packet(result)
        line = next(line for line in packet["investigationSection"]["lines"] if line["kind"] == "hypothesis")
        self.assertIn("반복 현금 입금(repeat_cash)", line["text"])
        self.assertEqual(line["factIds"], [cash_fact])
        judged = {item["itemId"]: item for item in packet["judge"]["items"]}
        four = repeat_deposit_alert()["graph"]["meta"]["repeatCashDeposit"]["evidenceTxIds"]
        self.assertEqual(judged["typology:repeat_cash"]["evidenceTxIds"], sorted(four))

    def test_uncertain_typology_keeps_the_checklist_for_the_reviewer(self):
        model = Model([find_cycles, suspicious], {"choice": "uncertain", "factIds": [], "chunkIds": []})
        result = self.run_flow(load_alert("cycle"), model)
        self.assertEqual(result["hold"]["reasonCode"], "typology_uncertain")
        packet = self.check_packet(result)
        kinds = {line["kind"] for line in packet["investigationSection"]["lines"]}
        self.assertIn("interpretation", kinds)
        self.assertNotIn("hypothesis", kinds)

    def test_fast_track_says_the_investigation_was_skipped_and_still_judges_the_hypothesis(self):
        model = Model([], cycle_hypothesis)
        result = self.run_flow(load_alert("cycle"), model, risk_source=HighRisk())
        self.assertEqual((result["status"], result["route"]), ("completed", "human_review"))
        section = result["investigationSection"]
        self.assertIn("path.skipped", {line["lineId"] for line in section["lines"]})
        self.assertFalse(any("itemId" in line for line in section["lines"]))
        items = [item["itemId"] for item in model.payloads["investigation_report_judge"][0]["items"]]
        self.assertEqual([item for item in items if item.startswith(("investigation:", "typology:"))], ["typology:cycle"])

    def test_model_failure_during_the_loop_still_shows_what_was_checked(self):
        model = Model([find_cycles, None])
        result = self.run_flow(load_alert("cycle"), model)
        self.assertEqual(result["hold"]["category"], "model_failure")
        packet = self.check_packet(result)
        texts = [line["text"] for line in packet["investigationSection"]["lines"]]
        self.assertIn(UNFINISHED, texts)
        self.assertTrue(any(line["lineId"] == "path.T1" for line in packet["investigationSection"]["lines"]))

    def test_truncated_graph_is_said_out_loud(self):
        result = self.run_flow(repeat_deposit_alert(), Model([None]))
        self.assertIn(TRUNCATED, [line["text"] for line in result["reviewPacket"]["investigationSection"]["lines"]])

    def test_tampered_evidence_is_caught_by_the_verifier_node(self):
        from investigation_steps import make_verifier
        result, _ = self.suspicious_run()
        state = deepcopy(result)
        row = next(row for row in state["evidence"] if row["factId"] == "inv.T1.cycleCount")
        row["value"] = 99
        # Rebuilt from the tampered record, so the section agrees with itself and its hash is right.
        state["investigationSection"] = build_section(state)
        update = make_verifier(self.tools.call)(state)
        self.assertEqual((update["status"], update["reasonCodes"]), ("rejected", ["investigation_section_invalid"]))
        self.assertIn("facts_mismatch", update["sectionVerification"]["errors"])

    def test_unverifiable_section_is_reported_and_not_shown_to_the_reviewer(self):
        from investigation_steps import make_human_review
        result, _ = self.suspicious_run()
        state = {key: value for key, value in deepcopy(result).items()
                 if key not in {"investigationSection", "sectionVerification"}}
        state["investigation"]["toolCalls"][0]["factIds"].append("inv.T1.invented")
        update = make_human_review(self.tools.call)(state)
        self.assertNotIn("investigationSection", update)
        self.assertIs(update["sectionVerification"]["valid"], False)
        self.assertIsNone(update["reviewPacket"]["investigationSection"])
        self.assertNotIn("approved", update["reviewPacket"]["allowedDecisions"])

    def test_zero_count_cannot_carry_a_suspicion_through_the_model_or_the_section(self):
        # A two-hop search cannot see the three-hop cycle that the target transfer closes: the count is 0.
        def too_short(payload):
            return answer(call_tool("find_cycles", payload["accounts"][0]["accountKey"], hops=2, windowHours=168))

        result = self.run_flow(load_alert("cycle"), Model([too_short, suspicious], cycle_hypothesis))
        self.assertEqual(result["hold"]["reasonCode"], "llm_output_rejected:suspicion_contradicted_by_value")
        state = deepcopy(result)
        step = suspicious({"facts": [{"factId": "inv.T1.cycleCount"}]})
        state["investigation"]["decisions"].append({**state["investigation"]["decisions"][-1], **step})
        self.assertIn("interpretations_mismatch", verify_section(state, build_section(state), self.tools.call)["errors"])

    def test_known_cycle_cannot_be_explained_away(self):
        for status in ("benign", "not_applicable"):
            with self.subTest(status):
                def denied(payload):
                    output = suspicious(payload)
                    next(row for row in output["checklist"] if row["itemId"] == "circularity").update(status=status)
                    return output

                result = self.run_flow(load_alert("cycle"), Model([find_cycles, denied], cycle_hypothesis))
                self.assertEqual(result["hold"]["reasonCode"], "llm_output_rejected:known_cycle_denied")

    def test_every_altered_part_of_the_section_is_refused(self):
        result, _ = self.suspicious_run()
        line = lambda section, kind: next(row for row in section["lines"] if row["kind"] == kind)  # noqa: E731
        cases = {
            "fact value": (lambda s: s["evidence"][0].update(value="999"), "facts_mismatch"),
            "evidence transactions": (lambda s: s["evidence"][0].update(evidenceTxIds=["TX-404"]), "facts_mismatch"),
            "unknown fact ID": (lambda s: line(s, "interpretation")["factIds"].append("inv.T9.x"), "facts_mismatch"),
            "dropped evidence row": (lambda s: s["evidence"].pop(), "facts_mismatch"),
            "interpretation wording": (lambda s: line(s, "interpretation").update(text="[자금 이동] 정상입니다."),
                                       "lines_mismatch"),
            "interpretation status": (lambda s: line(s, "interpretation").update(status="benign", factIds=[]),
                                      "interpretations_mismatch"),
            "dropped checklist line": (lambda s: s["lines"].remove(line(s, "interpretation")), "interpretations_mismatch"),
            "criminal conclusion": (lambda s: line(s, "notice").update(text="이 거래는 범죄입니다."), "wording_mismatch"),
            "hypothesis": (lambda s: line(s, "hypothesis").update(choice="fan_in"), "lines_mismatch"),
            "quote": (lambda s: s["citations"][0].update(quote="원문에 없는 문장"), "citations_mismatch"),
            "dropped citation": (lambda s: s["citations"].clear(), "citations_mismatch"),
            "extra transaction": (lambda s: s["expandedTransactions"].append({"txId": "X"}), "transactions_mismatch"),
            "markdown": (lambda s: s.update(markdown=s["markdown"] + "추가 문장"), "rendering_mismatch"),
            "other alert": (lambda s: s["identity"].update(graphSha256="0" * 64), "identity_mismatch"),
            "missing field": (lambda s: s.pop("lines"), "structure_mismatch"),
        }
        for name, (change, code) in cases.items():
            with self.subTest(name):
                section = deepcopy(result["investigationSection"])
                change(section)
                # Re-sealed and re-rendered unless that is what was altered, so only the content check can fail.
                if name != "markdown" and "lines" in section:
                    section["markdown"] = render(section["lines"])
                check = verify_section(result, seal(section), self.tools.call)
                self.assertFalse(check["valid"])
                self.assertIn(code, check["errors"])
        unsealed = {**result["investigationSection"], "sectionSha256": "0" * 64}
        self.assertEqual(verify_section(result, unsealed, self.tools.call)["errors"], ["rendering_mismatch"])
        self.assertTrue(verify_section(result, result["investigationSection"], self.tools.call)["valid"])

    def test_suspicion_resting_on_the_alert_alone_is_refused_even_if_the_run_recorded_it(self):
        result, _ = self.suspicious_run()
        state = deepcopy(result)
        row = next(row for row in state["investigation"]["decisions"][-1]["checklist"] if row["itemId"] == "circularity")
        row["factIds"] = ["alert.F1.ruleId"]
        self.assertIn("interpretations_mismatch",
                      verify_section(state, build_section(state), self.tools.call)["errors"])


class SectionTextTests(unittest.TestCase):
    """No graph, model or documents needed."""

    def test_alert_facts_of_the_matching_kind_still_do_not_confirm_suspicion(self):
        from investigation_section import _check_interpretations
        checklist = [{"itemId": "circularity", "status": "suspicious", "factIds": ["F.cycleCount"]}]
        state = {"investigation": {"decisions": [{"checklist": checklist}]}}
        for source, value, valid in (("alert_context", 1, False), ("graph_tools", 1, True), ("graph_tools", 0, False)):
            row = {"factId": "F.cycleCount", "source": source, "value": value}
            self.assertIs(_check_interpretations(state, checklist, {"F.cycleCount": row}), valid)

    def test_fixed_sentences_cover_every_status_and_never_conclude_a_crime(self):
        self.assertEqual(set(INTERPRETATIONS), set(CHECKLIST))
        texts = [text for row in INTERPRETATIONS.values() for text in row.values()] + list(LOOP_NOTES.values())
        texts += [NO_CUSTOMER_DATA, TRUNCATED, UNFINISHED, NOTICE]
        self.assertTrue(all(set(row) == {"suspicious", "benign"} for row in INTERPRETATIONS.values()))
        self.assertFalse([(word, text) for text in texts for word in FORBIDDEN if word in text])

    def test_every_loop_hold_reason_has_a_note(self):
        from evidence_check import HOLD_REASONS
        gate_only = {"risk_unavailable_without_facts", "truncated_graph_without_confirmation"}
        self.assertEqual(set(LOOP_NOTES), set(HOLD_REASONS) - gate_only)

    def test_every_fact_of_every_scenario_has_a_korean_label(self):
        for name, build in {**SCENARIOS, "repeat_deposit": repeat_deposit_alert}.items():
            state = initial_state(build())
            state = {**state, **alert_context(state)}
            evidence = state["evidence"] + make_basic_profile()(state)["evidence"]
            state = {**state, "evidence": evidence, "investigation": new_investigation()}
            run = make_graph_tools()
            account = state["alertContext"]["target"]["toAccountKey"]
            for action in ({"tool": "trace_funds", "direction": "forward", "hops": 2, "windowHours": 168},
                           {"tool": "find_cycles", "hops": 4, "windowHours": 168}, {"tool": "account_profile"},
                           {"tool": "expand_account"}):
                pending = {"accountKey": account, "direction": None, "hops": None, "windowHours": None, **action}
                update = run({**state, "investigation": {**state["investigation"], "pendingAction": pending}})
                state = {**state, **update, "evidence": state["evidence"] + update["evidence"]}
            for row in state["evidence"]:
                label = fact_label(row["factId"])
                with self.subTest(scenario=name, fact=row["factId"]):
                    self.assertRegex(label.split(" · ")[1], "[가-힣]")

    def test_expanded_transactions_travel_with_the_section_and_the_judge(self):
        from test_evidence_replay import EXPAND, PROFILE, investigated
        state = investigated(SCENARIOS["fan_in_mule"](), PROFILE, EXPAND)
        checklist = [{"itemId": item, "status": "benign", "factIds": ["inv.T2.addedTransactions"]} for item in CHECKLIST]
        state["investigation"]["decisions"] = [{"step": 1, "checklist": checklist, "action": CONCLUDE,
                                                "conclusion": "undetermined", "rationale": RATIONALE, "responseId": None}]
        section = build_section(state)
        self.assertEqual([edge["txId"] for edge in section["expandedTransactions"]], ["EXP-1", "EXP-2"])
        self.assertTrue(verify_section(state, section)["valid"])
        payload = {"items": [], "facts": [{"factId": "target.amountPaid"}], "transactions": [], "sources": []}
        extended = extend_judge_input(payload, section, [], state["alert"]["graph"]["edges"])
        self.assertEqual([tx["txId"] for tx in extended["transactions"]], ["EXP-1", "EXP-2"])

    def test_judge_input_shows_a_sample_of_transactions_and_says_when_the_count_is_a_minimum(self):
        from test_evidence_replay import investigated
        state = investigated(SCENARIOS["fan_in_mule"]())
        row = max(state["evidence"], key=lambda row: len(row["evidenceTxIds"]))
        self.assertGreater(len(row["evidenceTxIds"]), 8)
        section = {"lines": [{"kind": "interpretation", "itemId": "onward_flow", "status": "benign", "text": "문장",
                              "factIds": ["big"], "chunkIds": []}],
                   "evidence": [{**row, "factId": "big", "evidenceTxIds": (row["evidenceTxIds"] * 4)[:40]}],
                   "expandedTransactions": [], "markdown": "", "sectionSha256": ""}
        section["evidence"][0]["factId"] = "profile.receiver.flow.inCount"
        section["lines"][0]["factIds"] = ["profile.receiver.flow.inCount"]
        payload = {"items": [], "facts": [], "transactions": [], "sources": []}
        fact = extend_judge_input(payload, section, [], state["alert"]["graph"]["edges"])["facts"][0]
        self.assertEqual((len(fact["evidenceTxIds"]), fact["evidenceTxCount"]), (12, 40))
        self.assertNotIn("evidenceTxCountIsMinimum", fact)
        section["evidence"][0]["evidenceTruncated"] = True
        fact = extend_judge_input(payload, section, [], state["alert"]["graph"]["edges"])["facts"][0]
        self.assertIs(fact["evidenceTxCountIsMinimum"], True)

    def test_ambiguous_fact_ids_are_refused(self):
        section = {"lines": [{"kind": "interpretation", "itemId": "onward_flow", "status": "benign", "text": "문장",
                              "factIds": ["profile.receiver.flow.inCount"], "chunkIds": []}],
                   "evidence": [], "expandedTransactions": [], "markdown": "", "sectionSha256": ""}
        payload = {"items": [], "facts": [{"factId": "profile.receiver.flow.inCount"}], "transactions": [], "sources": []}
        with self.assertRaises(ValueError):
            extend_judge_input(payload, section, [], [])

    def test_the_judge_reads_each_original_section_once(self):
        first = {"chunkId": "doc:1", "title": "문서", "originalSection": "절 본문", "highlight": {"start": 0, "end": 2}}
        second = {"chunkId": "doc:2", "title": "문서", "originalSection": "절 본문", "highlight": {"start": 3, "end": 5}}
        other = {"chunkId": "doc:9", "title": "문서", "originalSection": "다른 절", "highlight": {"start": 0, "end": 1}}
        shared = share_sections({"items": [], "sources": [first, second, other]})
        self.assertEqual(shared["sources"], [first, {"chunkId": "doc:2", "title": "문서", "highlight": {"start": 3, "end": 5},
                                                     "sameSectionAs": "doc:1"}, other])
        self.assertIn("sameSectionAs", shared["sourceNote"])
        alone = {"items": [], "sources": [first, other]}
        self.assertIs(share_sections(alone), alone)

    def test_section_without_judgements_leaves_the_judge_input_alone(self):
        payload = {"items": [1], "facts": [], "transactions": [], "sources": []}
        self.assertIs(extend_judge_input(payload, {"lines": [], "evidence": [], "expandedTransactions": []}, [], []), payload)

    def test_insufficient_verdicts_need_no_citation(self):
        item = section_items({"lines": [{"kind": "interpretation", "itemId": "onward_flow", "status": "benign",
                                         "text": "문장", "factIds": ["F1"], "chunkIds": []}]})
        answer = {"items": [{"itemId": "investigation:onward_flow", "verdict": "insufficient", "factIds": [],
                             "chunkIds": []}]}
        self.assertEqual(own_evidence_downgrades({"items": item}, answer), (answer, {}))

    def test_composition_is_stable(self):
        from test_evidence_replay import investigated
        state = investigated(SCENARIOS["fan_in_mule"]())
        facts = {row["factId"]: row for row in state["evidence"]}
        self.assertEqual(render(compose(state, facts)), render(compose(deepcopy(state), facts)))


if __name__ == "__main__":
    unittest.main()
