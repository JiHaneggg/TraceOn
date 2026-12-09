"""Recompute the facts an investigation may cite, from the alert and the recorded tool calls.

A fact ID is only verifiable if its value can be obtained again without trusting the run
that produced it. The replay starts from the alert's graph and rule result, rebuilds the
account profiles, and repeats each graph tool call in order. Transactions that
expand_account loaded from the transaction store are not in the alert's graph: they are
replayed from the record, checked against that call's account and window, and reported
separately so a reader can look them up in the store. The replay does not query the store.
Each call's arguments must lie in the ranges the model was allowed: the tools compute whatever
they are given, so a record with, say, a year-long window would otherwise reproduce exactly.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from alert_context import alert_context
from basic_profile import make_basic_profile
from graph_contract import EDGE_FIELDS
from graph_tools import (DIRECTIONS, EXPANSION_DAYS, LEGACY_TOOLS_VERSION, TOOL_SPECS, TOOLS_VERSION, WINDOW_HOURS,
                         execute)
from investigation_state import initial_state
from investigator import focus_accounts, same_call


class ReplayError(ValueError):
    """The recorded investigation cannot be reproduced; the message is a short public code."""


class _Recorded:
    name = "recorded_expansion"

    def __init__(self, rows):
        self.rows = rows

    def lookup(self, account, since, as_of, limit):
        return self.rows


def _check_expansion(rows, account, as_of):
    end = datetime.fromisoformat(as_of)
    since = end - timedelta(days=EXPANSION_DAYS)
    for row in rows:
        if (set(row) != set(EDGE_FIELDS) or account not in (row["fromAccountKey"], row["toAccountKey"])
                or not since <= datetime.fromisoformat(row["timestamp"]) <= end):
            raise ReplayError("expanded_transaction_out_of_scope")


def _check_arguments(call):
    """The ranges investigator.make_validator allows; bool is refused where a number is meant."""
    spec, arguments = TOOL_SPECS.get(call["tool"]), call["arguments"]
    allowed = {"direction": DIRECTIONS, "windowHours": WINDOW_HOURS, "hops": spec and spec.get("hops", ())}
    if (spec is None or not isinstance(arguments, dict) or set(arguments) != set(spec["arguments"])
            or not isinstance(arguments["accountKey"], str)
            or any(isinstance(arguments[field], bool) or arguments[field] not in allowed[field]
                   for field in arguments if field in allowed)):
        raise ReplayError("tool_arguments_out_of_range")


def replay(alert, investigation=None, *, max_hops=4):
    """{"facts": {factId: row}, "transactions": {txId: edge}, "expandedTxIds": set}."""
    try:
        return _replay(alert, investigation, max_hops)
    except ReplayError:
        raise
    except (ValueError, KeyError, TypeError, ArithmeticError):
        raise ReplayError("investigation_record_invalid") from None


def _replay(alert, investigation, max_hops):
    state = initial_state(alert)
    update = alert_context(state)
    if update.get("status") == "rejected":
        raise ReplayError("alert_not_reproducible")
    state = {**state, **update}
    rows = state["evidence"] + make_basic_profile()(state)["evidence"]
    edges, as_of = list(state["alert"]["graph"]["edges"]), state["alert"]["graph"]["asOf"]
    original = {edge["txId"] for edge in edges}
    record = investigation or {"toolCalls": [], "addedEdges": []}
    added, position = record["addedEdges"], 0
    budget = {"maxHops": max_hops, "hopsExplored": 0}
    for number, call in enumerate(record["toolCalls"], 1):
        if call["callId"] != f"T{number}":
            raise ReplayError("tool_calls_out_of_order")
        if call.get("toolsVersion", LEGACY_TOOLS_VERSION) != TOOLS_VERSION:
            raise ReplayError("tool_version_mismatch")   # recorded by tools that computed differently
        _check_arguments(call)
        if any(same_call(call, earlier) for earlier in record["toolCalls"][:number - 1]):
            if call["refused"] != "repeated_call" or call["factIds"] or call["addedTransactions"]:
                raise ReplayError("tool_call_not_reproducible")
            continue
        loaded = added[position:position + call["addedTransactions"]]
        position += call["addedTransactions"]
        if loaded:
            _check_expansion(loaded, call["arguments"]["accountKey"], as_of)
        result = execute({"tool": call["tool"], **call["arguments"]}, call["callId"], edges, as_of,
                         focus_accounts(state), budget, _Recorded(loaded))
        if (result["refused"] != call["refused"] or result["addedEdges"] != loaded
                or [row["factId"] for row in result["facts"]] != call["factIds"]):
            raise ReplayError("tool_call_not_reproducible")
        edges += loaded
        rows += result["facts"]
    if position != len(added):
        raise ReplayError("unexplained_transactions")
    transactions = {edge["txId"]: edge for edge in edges}
    return {"facts": {row["factId"]: row for row in rows}, "transactions": transactions, "expandedTxIds": set(transactions) - original}
