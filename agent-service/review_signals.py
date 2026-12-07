"""Auxiliary review signals the backend attaches to a graph.

A signal puts a transaction in front of a person although the rules did not flag it.
It is recomputed from the graph here, under the same contract as rag-service evidence.py
and the backend's RepeatCashDeposit, before any node may cite it.
"""
from __future__ import annotations

from datetime import datetime, timedelta

REPEAT_CASH_DEPOSIT = "repeatCashDeposit"
POLICY_ID = "repeat-cash-deposit-v1"
PAYMENT_FORMAT = "Cash Deposit"
WINDOW_DAYS = 7
TRANSACTIONS = 4   # the target and the three deposits before it


def repeat_cash_deposit(graph):
    """Checked signal, or None when the graph carries none; raises ValueError on any mismatch."""
    signal = graph.get("meta", {}).get(REPEAT_CASH_DEPOSIT)
    if signal is None:
        return None
    if (not isinstance(signal, dict) or set(signal) != {"policyId", "windowDays", "transactionCount", "evidenceTxIds"}
            or signal["policyId"] != POLICY_ID or signal["windowDays"] != WINDOW_DAYS
            or signal["transactionCount"] != TRANSACTIONS):
        raise ValueError("Invalid repeat deposit policy")
    edges = {edge["txId"]: edge for edge in graph["edges"]}
    target, ids = edges[graph["targetTxId"]], signal["evidenceTxIds"]
    if (not isinstance(ids, list) or len(ids) != TRANSACTIONS
            or not all(isinstance(key, str) and key in edges for key in ids)
            or len(set(ids)) != TRANSACTIONS or ids[-1] != target["txId"]
            or ids[:-1] != sorted(ids[:-1], key=lambda key: (edges[key]["timestamp"], key))):
        raise ValueError("Invalid repeat deposit evidence IDs")
    as_of, start = datetime.fromisoformat(graph["asOf"]), datetime.fromisoformat(graph["windowStart"])
    if (as_of - start != timedelta(days=WINDOW_DAYS) or target["timestamp"] != graph["asOf"]
            or target["fromAccountKey"] == target["toAccountKey"]):
        raise ValueError("Invalid repeat deposit scope")
    for key in ids:
        edge = edges[key]
        if (any(edge[field] != target[field] for field in ("fromAccountKey", "toAccountKey"))
                or edge["paymentFormat"] != PAYMENT_FORMAT
                or key != target["txId"] and not start <= datetime.fromisoformat(edge["timestamp"]) < as_of):
            raise ValueError("Repeat deposit evidence does not match the transactions")
    return {"signalId": REPEAT_CASH_DEPOSIT, "policyId": POLICY_ID, "windowDays": WINDOW_DAYS,
            "transactionCount": TRANSACTIONS, "evidenceTxIds": list(ids),
            "firstTimestamp": edges[ids[0]]["timestamp"], "lastTimestamp": edges[ids[-1]]["timestamp"]}
