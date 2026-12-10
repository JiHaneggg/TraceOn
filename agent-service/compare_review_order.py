"""Pre-registered comparison of review orders on the V2 holdout (stage 3 experiment, 2026-12-09).

The gate closed none of the holdout's V2 alerts, so the agent's value is measured as the order in
which a person would review them:

    A  rule+ML risk score, highest first
    B  code-rule investigation: fixed tool calls (cycles and an onward trace from the receiver, a
       profile of the busiest direct counterparty) judged by the validator's own rules
       (investigator.shows_suspicion); most suspicious checklist items first, then risk
    C  LLM investigation: the real investigator loop; most suspicious items first, then risk
    C2 (secondary, fixed before any LLM run) the same runs ordered by conclusion
       (suspicious, then undetermined or none, then no_suspicion), then risk

Every V2 alert is investigated in C whatever the gate decided. The gate's first decision is still
computed and shown to the model as in a real run; the loop's later stop conditions are the real ones.
Typology, draft and Judge are not run: the order only needs the checklist. Rule-missed laundering
counts as missed in every arm. Settings are fixed before the run and recorded in the output.

    python agent-service/compare_review_order.py --output OUT.json                       # offline: A, B, plumbing
    python agent-service/compare_review_order.py --output OUT.json --mode openai --env-file .env
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import random
import subprocess
import sys
import time
from threading import Lock

import _paths
import investigation_graph
from alert_context import alert_context
from alert_rules import alert_rule_result
from basic_profile import make_basic_profile
from corpus import digest
from evaluate_investigation import ThreadIndexSource
from evidence_check import CONFIG_PATH, load_gate_config, make_evidence_check
from graph_tools import TOOLS_VERSION, NoExpansionSource, candidate_accounts, execute, tool_arguments
from investigation_graph import RECURSION_LIMIT, build_graph
from investigation_state import initial_state
from investigator import CHECKLIST, PROMPT, fact_scope, focus_accounts, shows_suspicion
from llm_client import LLMClient, configuration, read_env_file
from risk_score import DEFAULT_INDEX, HybridRiskScore, sha256_file
from run_packet import DEFAULT_MODEL

HOLDOUT = _paths.ROOT / "data" / "evaluation" / "HI-Small-v2" / "holdout.jsonl"
RECALL_SHARE = 0.95          # PPT: recall loss within 5%
BUDGETS = (25, 50, 100)
REPEAT_PER_LABEL = 20
BOOTSTRAP = 1000
UNAVAILABLE = {"auth", "configuration", "quota"}
CONCLUSION_RANK = {"suspicious": 0, "undetermined": 1, "no_suspicion": 2}


class FixedScores:
    def __init__(self, values):
        self.values = values

    def score(self, alert, context=None):
        return self.values[alert["graph"]["targetTxId"]]


def investigate_every_alert(config=None):
    """The real gate node, except that its first decision always continues to the investigation."""
    real = make_evidence_check(config)

    def evidence_check(state):
        investigation = state.get("investigation")
        if investigation and investigation["decisions"]:
            return real(state)
        gate = {**real(state)["gate"], "experimentRoute": "investigate"}
        return {"route": "investigate", "gate": gate,
                "trace": [{"node": "evidence_check", "outcome": "investigate", "reasonCode": gate["reasonCode"],
                           "llmCalls": 0}]}
    return evidence_check


def prepared(case, risk, profile_node):
    alert = {"graph": case["graph"], "ruleResult": alert_rule_result(case["graph"])}
    state = initial_state(alert)
    first = alert_context(state)
    if "status" in first:
        raise ValueError(f"alert rejected: {case['graph']['targetTxId']}")
    state = {**state, **first}
    scored = risk.score(alert)
    update = make_basic_profile(risk_source=FixedScores({alert["graph"]["targetTxId"]: scored}))(state)
    state = {**state, **update, "evidence": state["evidence"] + update["evidence"]}
    return alert, state, scored


def code_rule_investigation(state):
    """B: three fixed tool calls, then each item is suspicious when any fact shows it by the validator's rules."""
    graph = state["alert"]["graph"]
    edges, focus = graph["edges"], focus_accounts(state)
    receiver = focus[-1]
    counterparty = next((row["accountKey"] for row in candidate_accounts(edges, focus)
                         if row["distance"] == 1), None)
    blank = {"direction": None, "hops": None, "windowHours": None}
    plan = [{**blank, "tool": "find_cycles", "accountKey": receiver, "hops": 4, "windowHours": 168},
            {**blank, "tool": "trace_funds", "accountKey": receiver, "direction": "forward", "hops": 2,
             "windowHours": 168}]
    if counterparty:
        plan.append({**blank, "tool": "account_profile", "accountKey": counterparty})
    rows, calls = list(state["evidence"]), []
    for number, action in enumerate(plan, 1):
        call_id = f"T{number}"
        result = execute(action, call_id, edges, graph["asOf"], focus, {"maxHops": 4, "hopsExplored": 0},
                         NoExpansionSource())
        calls.append({"callId": call_id, "tool": action["tool"], "arguments": tool_arguments(action)})
        rows += result["facts"]
    scope = fact_scope(calls, focus)
    statuses = {}
    for item in CHECKLIST:
        # The counterparty's role is read from the counterparty, not from the alert's own accounts.
        usable = [row for row in rows if row["factId"].startswith("inv.T3.")] if item == "counterparty_role" else rows
        statuses[item] = "suspicious" if any(shows_suspicion(item, row, scope) for row in usable) else "other"
    return {"statuses": statuses, "suspicious": sum(value == "suspicious" for value in statuses.values()),
            "toolCalls": [[call["tool"], call["arguments"]] for call in calls]}


def llm_investigation(graph_runner, alert):
    started = time.perf_counter()
    state = graph_runner.invoke(initial_state(alert), {"recursion_limit": RECURSION_LIMIT})
    investigation = state.get("investigation") or {}
    decisions = investigation.get("decisions", [])
    checklist = decisions[-1]["checklist"] if decisions else None
    held = state.get("hold") or {}
    return {"statuses": {row["itemId"]: row["status"] for row in checklist} if checklist else None,
            "suspicious": sum(row["status"] == "suspicious" for row in checklist) if checklist else None,
            "conclusion": decisions[-1]["conclusion"] if decisions else None,
            "status": state["status"], "route": state.get("route"),
            "loopReason": (state.get("gate") or {}).get("loop", {}).get("reasonCode"),
            "holdReason": held.get("reasonCode"), "holdCategory": held.get("category"),
            "errorClass": held.get("errorClass"),
            "toolCalls": [[call["tool"], call["arguments"], call["refused"]] for call in investigation.get("toolCalls", [])],
            "llmCalls": state["budget"]["llmCalls"], "costUsd": state["budget"]["costUsd"],
            "seconds": round(time.perf_counter() - started, 1)}


# ---------------------------------------------------------------- metrics (fixed before the run)

def wilson(k, n, z=1.96):
    if n == 0:
        return None
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(centre - half, 4), round(centre + half, 4)]


def ordered(rows, arm):
    def key(row):
        tie = (-row["risk"], digest(row["txId"]))
        if arm == "A":
            return tie
        if arm == "C2":
            conclusion = row["C"]["conclusion"] if row.get("C") else None
            return (CONCLUSION_RANK.get(conclusion, 1), *tie)
        count = row[arm]["suspicious"] if row.get(arm) else None
        return (-(count or 0), *tie)
    return sorted(rows, key=key)


def order_metrics(rows, arm):
    laundering = sum(row["label"] for row in rows)
    normals = len(rows) - laundering
    target = math.ceil(RECALL_SHARE * laundering)
    found = seen_normals = 0
    for row in ordered(rows, arm):
        if found >= target:
            break
        found += row["label"]
        seen_normals += not row["label"]
    skipped = normals - seen_normals
    top = ordered(rows, arm)
    return {"laundering": laundering, "normals": normals, "recallTarget": target,
            "normalsReviewedAtTarget": seen_normals,
            "falsePositiveReduction": round(skipped / normals, 4) if normals else None,
            "falsePositiveReductionCi": wilson(skipped, normals),
            "launderingInTop": {k: sum(row["label"] for row in top[:k]) for k in BUDGETS}}


def bootstrap(rows, arms, rounds=BOOTSTRAP, seed=0):
    rng = random.Random(seed)
    diffs = {f"{a}-{b}": [] for a, b in (("C", "A"), ("C", "B"), ("B", "A"), ("C2", "A"))}
    for _ in range(rounds):
        sample = [rows[rng.randrange(len(rows))] for _ in rows]
        sample = [{**row, "txId": f"{row['txId']}#{i}"} for i, row in enumerate(sample)]
        value = {arm: order_metrics(sample, arm)["falsePositiveReduction"] or 0 for arm in arms}
        for pair in diffs:
            a, b = pair.split("-", 1)
            if a in value and b in value:
                diffs[pair].append(value[a] - value[b])
    out = {}
    for pair, values in diffs.items():
        if values:
            values.sort()
            out[pair] = {"mean": round(sum(values) / len(values), 4),
                         "ci": [round(values[int(0.025 * len(values))], 4), round(values[int(0.975 * len(values)) - 1], 4)]}
    return out


def summarize(rows, repeats):
    arms = ["A", "B"] + (["C", "C2"] if all(row.get("C") for row in rows) else [])
    result = {arm: order_metrics(rows, arm) for arm in arms}
    result["pairedBootstrap"] = bootstrap(rows, arms)
    llm = [row["C"] for row in rows if row.get("C")]
    if llm:
        no_suspicion = [row for row in rows if row.get("C") and row["C"]["conclusion"] == "no_suspicion"]
        laundering_ns = sum(row["label"] for row in no_suspicion)
        def stats(key):
            values = sorted(run[key] for run in llm)
            return {"mean": round(sum(values) / len(values), 4), "p95": values[min(len(values) - 1, int(0.95 * len(values)))],
                    "max": values[-1]}
        result["C_details"] = {
            "withChecklist": sum(run["statuses"] is not None for run in llm),
            "noSuspicion": {"alerts": len(no_suspicion), "laundering": laundering_ns,
                            "launderingShareCi": wilson(laundering_ns, len(no_suspicion))},
            "outcomes": _count(f"{run['status']}:{run['holdReason'] or run['route']}" for run in llm),
            "llmCalls": stats("llmCalls"), "seconds": stats("seconds"), "costUsd": stats("costUsd"),
            "totalCostUsd": round(sum(run["costUsd"] for run in llm), 4),
            "suspiciousCountByLabel": {str(label): _count(row["C"]["suspicious"] for row in rows if row["label"] == label)
                                       for label in (1, 0)}}
    result["B_details"] = {"suspiciousCountByLabel": {str(label): _count(row["B"]["suspicious"] for row in rows
                                                                         if row["label"] == label) for label in (1, 0)}}
    if repeats:
        changed = sum(len({run["suspicious"] for run in runs}) > 1 for runs in repeats.values())
        items = [len({(run["statuses"] or {}).get(item) for run in runs}) == 1
                 for runs in repeats.values() for item in CHECKLIST]
        result["repeats"] = {"alerts": len(repeats), "runsEach": len(next(iter(repeats.values()))),
                             "suspiciousCountChanged": changed, "changedShareCi": wilson(changed, len(repeats)),
                             "itemStatusAgreement": round(sum(items) / len(items), 4)}
    return result


def _count(values):
    out = {}
    for value in values:
        out[str(value)] = out.get(str(value), 0) + 1
    return dict(sorted(out.items()))


def git_head():
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=_paths.ROOT, capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", choices=("offline", "openai"), default="offline")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--max-cost", type=float, default=3.0)
    parser.add_argument("--repeat", type=int, choices=range(0, 4), default=2)
    parser.add_argument("--limit", type=int, help="first N alerts only (plumbing checks)")
    parser.add_argument("--plan", type=Path, help="the pre-registration document, hashed into the output")
    args = parser.parse_args()
    live = args.mode == "openai"
    env = read_env_file(args.env_file) if args.env_file else None
    key, model = configuration(env) if live else ("", "")
    client = LLMClient(env=env if live else {}, model=(model or DEFAULT_MODEL) if live else None)
    if live and not key:
        parser.error("openai mode needs OPENAI_API_KEY (--env-file)")

    config = load_gate_config()
    stamp = {"experiment": "review-order-v1", "commit": git_head(), "scriptSha256": sha256_file(__file__),
             "gateConfig": config["version"], "gateConfigSha256": sha256_file(CONFIG_PATH),
             "investigatorPromptSha256": hashlib.sha256(PROMPT.encode("utf-8")).hexdigest(),
             "toolsVersion": TOOLS_VERSION, "sampleSha256": sha256_file(HOLDOUT),
             "model": client.model if live else None, "mode": args.mode,
             "planSha256": sha256_file(args.plan) if args.plan else None,
             "metric": {"orders": ["A", "B", "C", "C2"], "recallShare": RECALL_SHARE, "budgets": list(BUDGETS), "bootstrap": BOOTSTRAP,
                        "repeatPerLabel": REPEAT_PER_LABEL if args.repeat else 0, "repeatRuns": args.repeat}}
    progress_path = args.output.with_suffix(".progress.jsonl")
    done = {}
    if progress_path.exists():
        lines = progress_path.read_text(encoding="utf-8").splitlines()
        if json.loads(lines[0]) != stamp:
            raise SystemExit("progress file belongs to a different setup")
        for line in lines[1:]:
            entry = json.loads(line)
            done[(entry["txId"], entry["run"])] = entry["result"]
    else:
        progress_path.write_text(json.dumps(stamp, ensure_ascii=False) + "\n", encoding="utf-8")

    cases = [json.loads(line) for line in HOLDOUT.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows, alerts = [], {}
    with closing(HybridRiskScore()) as risk:
        if set(risk.training_ids or ()) & {case["graph"]["targetTxId"] for case in cases}:
            raise SystemExit("a training target is in the holdout")
        missed = 0
        for case in cases:
            alert, state, scored = prepared(case, risk, None)
            if not state["alertContext"]["flagged"]:
                missed += case["expectedLabel"]
                continue
            tx = alert["graph"]["targetTxId"]
            rows.append({"txId": tx, "label": case["expectedLabel"], "pattern": case["expectedPatternType"],
                         "risk": scored["score"], "B": code_rule_investigation(state)})
            alerts[tx] = (alert, scored)
            if args.limit and len(rows) >= args.limit:
                break
    print(f"{len(rows)} V2 alerts ({sum(r['label'] for r in rows)} laundering), rule-missed laundering {missed}",
          file=sys.stderr, flush=True)

    investigation_graph.make_evidence_check = investigate_every_alert
    runner = build_graph(risk_source=FixedScores({tx: scored for tx, (_, scored) in alerts.items()}),
                         gate_config=config, llm_client=client, graph_source=ThreadIndexSource(DEFAULT_INDEX))
    by_label = {label: sorted((row["txId"] for row in rows if row["label"] == label), key=digest)
                for label in (1, 0)}
    repeat_ids = by_label[1][:REPEAT_PER_LABEL] + by_label[0][:REPEAT_PER_LABEL] if args.repeat else []
    jobs = [(row["txId"], 0) for row in rows] + [(tx, run) for run in range(1, args.repeat + 1) for tx in repeat_ids]
    pending = [job for job in jobs if job not in done] if live else []   # offline: A and B only
    spent = sum(result["costUsd"] for result in done.values())
    lock, stopped = Lock(), None
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        for offset in range(0, len(pending), args.workers):
            if spent >= args.max_cost:
                stopped = f"cost cap ${args.max_cost} reached"
                break
            batch = pending[offset:offset + args.workers]
            futures = {executor.submit(llm_investigation, runner, alerts[tx][0]): (tx, run) for tx, run in batch}
            for future in as_completed(futures):
                tx, run = futures[future]
                result = future.result()
                with lock:
                    done[(tx, run)] = result
                    spent += result["costUsd"]
                    with progress_path.open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps({"txId": tx, "run": run, "result": result}, ensure_ascii=False) + "\n")
                if live and result["errorClass"] in UNAVAILABLE:
                    stopped = f"model unavailable ({result['holdReason']})"
            print(f"{len(done)}/{len(jobs)} runs, ${spent:.4f}", file=sys.stderr, flush=True)
            if stopped:
                break

    for row in rows:
        row["C"] = done.get((row["txId"], 0))
    repeats = {tx: [done[(tx, run)] for run in range(args.repeat + 1)] for tx in repeat_ids
               if all((tx, run) in done for run in range(args.repeat + 1))}
    output = {**stamp, "stoppedEarly": stopped, "alerts": len(rows), "ruleMissedLaundering": missed,
              "spentUsd": round(spent, 4), "results": summarize(rows, repeats), "rows": rows,
              "repeatRuns": {tx: runs[1:] for tx, runs in repeats.items()}}
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({key: output[key] for key in ("alerts", "ruleMissedLaundering", "spentUsd", "stoppedEarly")}
                     | {"results": {k: v for k, v in output["results"].items()}}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
