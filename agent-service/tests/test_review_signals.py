"""Auxiliary review signals: recomputed from the graph, and never closed by the gate."""
import unittest

from support import HAS_LANGGRAPH, repeat_deposit_alert

from alert_context import alert_context
from basic_profile import make_basic_profile
from evidence_check import SIGNAL_HINTS, make_evidence_check
from investigation_state import initial_state
from review_signals import repeat_cash_deposit

CONFIG = {"version": "test", "riskCut": 0.5, "signalHints": list(SIGNAL_HINTS)}
FIELD = "repeatCashDeposit"


def altered(change):
    alert = repeat_deposit_alert()
    change(alert["graph"])
    return alert["graph"]


def edit(number, **fields):
    return lambda graph: graph["edges"][number].update(fields)


def signal_edit(change):
    return lambda graph: change(graph["meta"][FIELD])


# Same boundary cases as the team's demo: order, direction, window, format and count.
BROKEN = {
    "reverse_direction": edit(1, fromAccountKey="910:DEMO0B", toAccountKey="910:DEMO0A"),
    "same_timestamp_as_target": edit(2, timestamp="2023-04-08T12:00:00"),
    "before_the_window": edit(0, timestamp="2023-04-01T11:59:59"),
    "other_payment_format": edit(1, paymentFormat="Cash"),
    "three_transactions": signal_edit(lambda signal: signal.update(
        transactionCount=3, evidenceTxIds=signal["evidenceTxIds"][1:])),
    "unknown_transaction": signal_edit(lambda signal: signal["evidenceTxIds"].__setitem__(0, "TX-910099999")),
    "repeated_transaction": signal_edit(lambda signal: signal["evidenceTxIds"].__setitem__(
        0, signal["evidenceTxIds"][1])),
    "unsorted": signal_edit(lambda signal: signal["evidenceTxIds"].__setitem__(
        slice(0, 2), signal["evidenceTxIds"][1::-1])),
    "target_not_last": signal_edit(lambda signal: signal["evidenceTxIds"].reverse()),
    "other_policy": signal_edit(lambda signal: signal.update(policyId="repeat-cash-deposit-v2")),
    "extra_field": signal_edit(lambda signal: signal.update(confidence=1)),
    "one_day_window": lambda graph: graph.update(windowStart="2023-04-07T12:00:00"),
}


class SignalTests(unittest.TestCase):
    def test_signal_is_recomputed_from_the_transactions(self):
        signal = repeat_cash_deposit(repeat_deposit_alert()["graph"])
        self.assertEqual(signal["evidenceTxIds"],
                         ["TX-910000001", "TX-910000002", "TX-910000003", "TX-910000004"])
        self.assertEqual((signal["firstTimestamp"], signal["lastTimestamp"]),
                         ("2023-04-01T12:00:00", "2023-04-08T12:00:00"))

    def test_graph_without_a_signal_has_none(self):
        self.assertIsNone(repeat_cash_deposit(altered(lambda graph: graph["meta"].pop(FIELD))))

    def test_every_broken_signal_is_refused(self):
        for name, change in BROKEN.items():
            with self.subTest(name), self.assertRaises(ValueError):
                repeat_cash_deposit(altered(change))

    def test_rag_service_accepts_and_refuses_the_same_signals(self):
        try:
            from evidence import repeat_deposit_evidence
        except ImportError:
            self.skipTest("rag-service without the repeat deposit signal")

        def rag_accepts(graph):
            edges = {edge["txId"]: edge for edge in graph["edges"]}
            try:
                return repeat_deposit_evidence(graph, edges[graph["targetTxId"]], edges) is not None
            except ValueError:
                return False

        self.assertTrue(rag_accepts(repeat_deposit_alert()["graph"]))
        for name, change in BROKEN.items():
            with self.subTest(name):
                self.assertFalse(rag_accepts(altered(change)))


class SignalRoutingTests(unittest.TestCase):
    def profiled(self, alert, score=None):
        class Risk:
            def score(self, alert, context=None):
                return ({"status": "unavailable", "reason": "test"} if score is None
                        else {"status": "computed", "score": score})

        state = initial_state(alert)
        state = {**state, **alert_context(state)}
        if state["status"] == "rejected":
            return state
        update = make_basic_profile(risk_source=Risk())(state)
        return {**state, **update, "evidence": state["evidence"] + update["evidence"]}

    def gate(self, state):
        return {**state, **make_evidence_check(CONFIG)(state)}

    def test_auxiliary_candidate_is_investigated_whatever_the_risk_score_says(self):
        for score in (None, 0.0, 0.9):
            with self.subTest(score=score):
                state = self.gate(self.profiled(repeat_deposit_alert(), score))
                self.assertIs(state["alertContext"]["flagged"], False)
                self.assertEqual((state["route"], state["gate"]["reasonCode"], state["status"]),
                                 ("investigate", "auxiliary_review_signal", "running"))
                self.assertEqual(state["gate"]["reviewSignals"], [FIELD])

    def test_unflagged_transaction_without_a_signal_is_still_not_an_alert(self):
        alert = repeat_deposit_alert()
        alert["graph"]["meta"].pop(FIELD)
        state = self.gate(self.profiled(alert))
        self.assertEqual((state["status"], state["gate"]["reasonCode"]), ("closed", "rule_not_flagged"))

    def test_signal_on_a_flagged_low_risk_alert_stops_the_gate_from_closing_it(self):
        state = self.profiled(repeat_deposit_alert(), 0.1)
        state["alertContext"]["flagged"] = True
        state["profile"]["hints"] = []   # low risk, no signal facts: the branch that would close it
        for truncated in (True, False):
            state["alertContext"]["scope"]["subgraphTruncated"] = truncated
            update = self.gate(state)
            self.assertEqual((update["route"], update["gate"]["reasonCode"]),
                             ("investigate", "auxiliary_review_signal"))

    def test_signal_facts_can_be_cited_with_their_transactions(self):
        facts = {row["factId"]: row for row in self.profiled(repeat_deposit_alert())["evidence"]}
        row = facts["alert.signal.repeatCashDeposit.transactionCount"]
        self.assertEqual((row["value"], len(row["evidenceTxIds"]), row["source"]), (4, 4, "alert_context"))

    def test_altered_signal_rejects_the_alert_instead_of_dropping_the_signal(self):
        alert = repeat_deposit_alert()
        BROKEN["other_payment_format"](alert["graph"])
        state = self.profiled(alert)
        self.assertEqual((state["status"], state["reasonCodes"]), ("rejected", ["review_signal_mismatch"]))

    @unittest.skipUnless(HAS_LANGGRAPH, "langgraph not installed")
    def test_full_graph_leaves_the_candidate_in_human_review(self):
        from investigation_graph import run_investigation
        from llm_client import LLMClient
        result = run_investigation(repeat_deposit_alert(), llm_client=LLMClient(env={}))
        self.assertEqual(result["status"], "held")
        self.assertIs(result["humanReviewRequired"], True)


if __name__ == "__main__":
    unittest.main()
