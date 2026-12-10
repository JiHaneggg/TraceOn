"""Count the Cash in FAN_IN evidence on the V2 holdout's rule alerts (2026-12-10, no model call).

Evidence policy v1 met the FAN_IN Cash condition only when every evidence transaction was Cash, so
every gathering draft said "Cash 조건 미충족". Policy v2 (37947d1, the index shared on 12/7) drops the
condition and states how many of the evidence transactions are Cash. This counts what those lines say
on the 187 V2 alerts, and whether Cash in the gathering evidence tells laundering from normal.

    python agent-service/count_fan_in_cash.py --output OUT.json
"""
from __future__ import annotations

import argparse
import json
from math import comb
from pathlib import Path

import _paths  # noqa: F401
from alert_context import alert_context
from alert_rules import alert_rule_result
from compare_review_order import HOLDOUT, wilson
from investigation_state import initial_state


def fisher(a, b, c, d):
    """Two-sided Fisher exact test of the table [[a, b], [c, d]]."""
    n, row, col = a + b + c + d, a + b, a + c
    def p(x):
        return comb(row, x) * comb(n - row, col - x) / comb(n, col)
    observed = p(a)
    return round(min(1.0, sum(p(x) for x in range(max(0, col - (n - row)), min(row, col) + 1)
                              if p(x) <= observed * (1 + 1e-9))), 4)


def alert_rows(cases):
    rows = []
    for case in cases:
        alert = {"graph": case["graph"], "ruleResult": alert_rule_result(case["graph"])}
        context = alert_context(initial_state(alert))["alertContext"]
        if not context["flagged"]:
            continue
        formats = {edge["txId"]: edge["paymentFormat"].casefold() for edge in case["graph"]["edges"]}
        fan_in = []
        for finding in context["findings"]:
            if finding["ruleId"] == "FAN_IN":
                ids = set(finding["evidenceTxIds"])
                fan_in.append({"findingId": finding["findingId"], "transactions": len(ids),
                               "cash": sum(formats[tx] == "cash" for tx in ids)})
        rows.append({"txId": context["targetTxId"], "label": case["expectedLabel"],
                     "targetCash": context["target"]["paymentFormat"].casefold() == "cash", "fanIn": fan_in})
    return rows


def summarize(rows):
    def part(k, n):
        return {"count": k, "n": n, "share": round(k / n, 4) if n else None, "ci": wilson(k, n)}
    out, mixed = {}, {}
    for label, name in ((1, "laundering"), (0, "normal")):
        group = [row for row in rows if row["label"] == label]
        findings = [f for row in group for f in row["fanIn"]]
        sizes = sorted(f["transactions"] for f in findings)
        some = sum(f["cash"] > 0 for f in findings)
        mixed[name] = (some, len(findings) - some)
        out[name] = {"alerts": len(group),
                     "alertsWithFanIn": sum(bool(row["fanIn"]) for row in group),
                     "fanInFindings": len(findings),
                     "allCash": part(sum(f["cash"] == f["transactions"] > 0 for f in findings), len(findings)),
                     "anyCash": part(some, len(findings)),
                     "cashTransactions": part(sum(f["cash"] for f in findings), sum(sizes)),
                     "targetCash": part(sum(row["targetCash"] for row in group), len(group)),
                     "transactionsPerFinding": {"min": sizes[0], "median": sizes[len(sizes) // 2], "max": sizes[-1]}
                     if sizes else None}
    target = {name: (out[name]["targetCash"]["count"], out[name]["alerts"] - out[name]["targetCash"]["count"])
              for name in out}
    out["fisher"] = {"anyCash": fisher(*mixed["laundering"], *mixed["normal"]),
                     "targetCash": fisher(*target["laundering"], *target["normal"])}
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cases = [json.loads(line) for line in HOLDOUT.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = alert_rows(cases)
    output = {"alerts": len(rows), "results": summarize(rows), "rows": rows}
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"alerts": output["alerts"], "results": output["results"]}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
