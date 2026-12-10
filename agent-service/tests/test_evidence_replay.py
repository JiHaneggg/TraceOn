"""Every fact an investigation cites is recomputed from the alert and the recorded tool calls."""
from copy import deepcopy
import unittest

from support import HAS_LANGGRAPH, repeat_deposit_alert

from alert_context import alert_context
from basic_profile import make_basic_profile
from evidence_replay import ReplayError, replay
from investigation_state import initial_state
from investigator import focus_accounts, make_graph_tools, new_investigation
from synthetic_graphs import SCENARIOS


class Store:
    """Transaction store with two earlier transfers of any account it is asked about."""
    name = "test_store"

    def __init__(self, as_of):
        self.as_of = as_of

    def lookup(self, account, since, as_of, limit):
        day = as_of[:10]
        return [{"txId": f"EXP-{number}", "timestamp": f"{day}T00:00:0{number}", "fromAccountKey": f"700:X{number}",
                 "toAccountKey": account, "amountPaid": "10.00", "paymentCurrency": "US Dollar",
                 "amountReceived": "10.00", "receivingCurrency": "US Dollar", "paymentFormat": "ACH"}
                for number in (1, 2)]


def investigated(alert, *actions, store=True):
    """Run the real tools the way the graph does, without a model."""
    state = initial_state(alert)
    state = {**state, **alert_context(state)}
    update = make_basic_profile()(state)
    state = {**state, **update, "evidence": state["evidence"] + update["evidence"]}
    state["investigation"] = new_investigation()
    run = make_graph_tools(Store(alert["graph"]["asOf"]) if store else None)
    receiver = focus_accounts(state)[-1]
    for action in actions:
        pending = {"accountKey": receiver, "direction": None, "hops": None, "windowHours": None, **action}
        state["investigation"] = {**state["investigation"], "pendingAction": pending}
        update = run(state)
        state = {**state, **update, "evidence": state["evidence"] + update["evidence"]}
    return state


TRACE = {"tool": "trace_funds", "direction": "forward", "hops": 2, "windowHours": 168}
CYCLES = {"tool": "find_cycles", "hops": 3, "windowHours": 168}
PROFILE = {"tool": "account_profile"}
EXPAND = {"tool": "expand_account"}


class ReplayTests(unittest.TestCase):
    def assert_fails(self, code, state):
        with self.assertRaises(ReplayError) as caught:
            replay(state["alert"], state["investigation"])
        self.assertEqual(str(caught.exception), code)

    def test_replay_reproduces_every_fact_of_every_scenario_and_tool(self):
        alerts = {name: build() for name, build in SCENARIOS.items()}
        for name, alert in {**alerts, "repeat_deposit": repeat_deposit_alert()}.items():
            with self.subTest(name):
                state = investigated(alert, TRACE, CYCLES, PROFILE, store=False)
                facts = replay(state["alert"], state["investigation"])["facts"]
                self.assertEqual(facts, {row["factId"]: row for row in state["evidence"]})
                self.assertTrue(any(fact.startswith("inv.T3.") for fact in facts))

    def test_expanded_transactions_are_replayed_in_order_and_listed_separately(self):
        state = investigated(SCENARIOS["fan_in_mule"](), PROFILE, EXPAND, TRACE)
        result = replay(state["alert"], state["investigation"])
        self.assertEqual(result["facts"], {row["factId"]: row for row in state["evidence"]})
        self.assertEqual(result["expandedTxIds"], {"EXP-1", "EXP-2"})
        self.assertLessEqual(result["expandedTxIds"], set(result["transactions"]))

    def test_refused_repeated_call_adds_nothing(self):
        state = investigated(SCENARIOS["fan_in_mule"](), PROFILE, PROFILE)
        self.assertEqual(state["investigation"]["toolCalls"][1]["refused"], "repeated_call")
        self.assertEqual(set(replay(state["alert"], state["investigation"])["facts"]),
                         {row["factId"] for row in state["evidence"]})
        for field, value in (("factIds", ["inv.T2.flow.inCount"]), ("refused", None), ("addedTransactions", 1)):
            with self.subTest(field):
                altered = {**state, "investigation": deepcopy(state["investigation"])}
                altered["investigation"]["toolCalls"][1][field] = value
                self.assert_fails("tool_call_not_reproducible", altered)

    def test_alert_without_an_investigation_replays_its_profile(self):
        alert = SCENARIOS["fan_in_mule"]()
        self.assertEqual(replay(alert)["facts"],
                         {row["factId"]: row for row in investigated(alert)["evidence"]})

    @unittest.skipUnless(HAS_LANGGRAPH, "langgraph not installed")
    def test_replay_matches_the_evidence_the_graph_recorded(self):
        from investigation_graph import run_investigation
        from llm_client import LLMClient
        result = run_investigation(SCENARIOS["cycle_layering"](), llm_client=LLMClient(env={}))
        self.assertEqual(replay(result["alert"], result["investigation"])["facts"],
                         {row["factId"]: row for row in result["evidence"]})

    def test_altered_records_are_not_reproducible(self):
        base = investigated(SCENARIOS["fan_in_mule"](), EXPAND, TRACE)

        def altered(change):
            state = {**base, "alert": deepcopy(base["alert"]), "investigation": deepcopy(base["investigation"])}
            change(state)
            return state

        calls = lambda state: state["investigation"]["toolCalls"]  # noqa: E731
        edges = lambda state: state["investigation"]["addedEdges"]  # noqa: E731
        cases = {
            "tool_call_not_reproducible": [
                lambda s: calls(s)[1]["factIds"].append("inv.T2.invented"),
                lambda s: calls(s)[1]["arguments"].update(hops=1),
                lambda s: calls(s)[0].update(refused="hop_limit"),
                lambda s: calls(s)[1].update(refused="repeated_call")],
            "tool_calls_out_of_order": [lambda s: calls(s).reverse()],
            # A record from the earlier tools (no version: cycles that started at the account) or another version.
            "tool_version_mismatch": [lambda s: calls(s)[0].pop("toolsVersion"),
                                      lambda s: calls(s)[1].update(toolsVersion="graph-tools-v9")],
            "unexplained_transactions": [lambda s: edges(s).append(dict(edges(s)[0], txId="EXP-9"))],
            "expanded_transaction_out_of_scope": [
                lambda s: edges(s)[0].update(toAccountKey="700:OTHER"),
                lambda s: edges(s)[0].update(timestamp="2001-01-01T00:00:00"),
                lambda s: edges(s)[0].update(isLaundering="1")],
            "alert_not_reproducible": [lambda s: s["alert"]["ruleResult"].update(ruleScore=1)],
            "tool_arguments_out_of_range": [lambda s: calls(s)[1]["arguments"].update(hops=True),
                                            lambda s: calls(s)[1]["arguments"].update(windowHours=48),
                                            lambda s: calls(s)[1]["arguments"].pop("direction"),
                                            lambda s: calls(s)[0]["arguments"].update(hops=2),
                                            lambda s: calls(s)[0].update(tool="delete_account")],
            "investigation_record_invalid": [lambda s: calls(s)[0].pop("arguments")],
        }
        for code, changes in cases.items():
            for number, change in enumerate(changes):
                with self.subTest(code=code, number=number):
                    self.assert_fails(code, altered(change))


class ReplayArgumentTests(unittest.TestCase):
    def test_a_call_outside_the_allowed_ranges_is_refused_even_though_it_reproduces(self):
        """The tools run whatever they are given; the model could never have asked for these."""
        for action in ({**TRACE, "windowHours": 24 * 365}, {**TRACE, "direction": "sideways"},
                       {**CYCLES, "hops": 9}):
            with self.subTest(action=action):
                state = investigated(SCENARIOS["fan_in_mule"](), action, store=False)
                with self.assertRaises(ReplayError) as caught:
                    replay(state["alert"], state["investigation"])
                self.assertEqual(str(caught.exception), "tool_arguments_out_of_range")


if __name__ == "__main__":
    unittest.main()
