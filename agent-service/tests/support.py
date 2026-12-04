"""Shared helpers for agent-service tests (synthetic fixtures only, no DB or network)."""
from copy import deepcopy
import json
from pathlib import Path
import sys

SERVICE = Path(__file__).resolve().parents[1]
if str(SERVICE) not in sys.path:
    sys.path.insert(0, str(SERVICE))

FIXTURES = SERVICE.parent / "rag-service" / "examples" / "agent-workflow"
ALERTS = {"cycle": "request.json", "fan_in": "request-judge-holdout.json"}


def load_alert(name="cycle"):
    return deepcopy(json.loads((FIXTURES / ALERTS[name]).read_text(encoding="utf-8")))


def repeat_deposit_alert(forwarded=False):
    """Four same-direction cash deposits in seven days that the rules do not flag (backend contract).

    forwarded adds an onward path from the receiver, so an investigation has something to find.
    """
    import _paths  # noqa: F401
    from rules import score
    ids = [f"TX-91000000{number}" for number in range(1, 5)]
    times = ("2023-04-01T12:00:00", "2023-04-06T09:00:00", "2023-04-07T10:00:00", "2023-04-08T12:00:00")
    edges = [{"txId": tx, "timestamp": time, "fromAccountKey": "910:DEMO0A", "toAccountKey": "910:DEMO0B",
              "amountPaid": f"{number}.25", "paymentCurrency": "US Dollar", "amountReceived": f"{number}.25",
              "receivingCurrency": "US Dollar", "paymentFormat": "Cash Deposit"}
             for number, (tx, time) in enumerate(zip(ids, times), 101)]
    if forwarded:
        edges += [{**edges[2], "txId": f"TX-92000000{number}", "timestamp": f"2023-04-07T1{number}:00:00",
                   "fromAccountKey": source, "toAccountKey": target, "paymentFormat": "ACH"}
                  for number, source, target in ((1, "910:DEMO0B", "910:DEMO0C"), (2, "910:DEMO0C", "910:DEMO0D"))]
        edges.sort(key=lambda edge: (edge["timestamp"], edge["txId"]))
    accounts = sorted({edge[key] for edge in edges for key in ("fromAccountKey", "toAccountKey")})
    graph = {"schemaVersion": "1.0", "targetTxId": ids[-1], "asOf": times[-1], "windowStart": times[0],
             "edges": edges, "nodes": [{"accountKey": key} for key in accounts],
             "meta": {"hops": 2, "maxNeighbors": 50, "maxEdges": 1000, "truncated": True,
                      "timeDirection": "past-only", "sourceScope": "synthetic", "sourceGraphComplete": False,
                      "repeatCashDeposit": {"policyId": "repeat-cash-deposit-v1", "windowDays": 7,
                                            "transactionCount": 4, "evidenceTxIds": ids}}}
    return {"graph": graph, "ruleResult": score(graph)}


try:
    import langgraph  # noqa: F401
    HAS_LANGGRAPH = True
except ImportError:
    HAS_LANGGRAPH = False
