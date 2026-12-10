"""Typology accuracy on the V2 typed laundering alerts (2026-12-09).

v1 was pre-registered and run once on the holdout (3/51). v2 adds --split: the typology changes made after
it are developed on the validation split and checked on the holdout once.

The real flow (gate-v1, its fast track included -> investigation -> typology -> draft -> verification),
Judge off. Scored against the IBM pattern mapped to cycle / fan_in / fan_out / other, next to two
baselines on the same alerts: always "other", and the rule mapping (CYCLE, then FAN_IN, then FAN_OUT
rule on the target, else other). No answer counts as wrong. Settings are fixed before the run.

    python agent-service/compare_typology.py --output OUT.json --rag-service ../TraceOn-team-demo/rag-service \\
        --corpus ../TraceOn-team-demo/data/rag/index.json [--mode openai --env-file .env]
"""
from __future__ import annotations

import sys
from pathlib import Path

# The corpus must be read by the rag-service that published it: put that one ahead of the sibling copy
# before anything imports a rag-service module (agent-service modules keep precedence).
if "--rag-service" in sys.argv:
    sys.path.insert(1, str(Path(sys.argv[sys.argv.index("--rag-service") + 1]).resolve()))

import argparse  # noqa: E402
from concurrent.futures import ThreadPoolExecutor, as_completed  # noqa: E402
from contextlib import closing, nullcontext  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import time  # noqa: E402

import _paths  # noqa: E402
from agent_tools import AgentTools  # noqa: E402
from alert_context import alert_context  # noqa: E402
from alert_rules import alert_rule_result  # noqa: E402
from compare_review_order import FixedScores, git_head, wilson  # noqa: E402
from evaluate_investigation import ThreadIndexSource  # noqa: E402
from evidence_check import CONFIG_PATH, load_gate_config  # noqa: E402
from investigation_graph import RECURSION_LIMIT, build_graph  # noqa: E402
from investigation_state import initial_state  # noqa: E402
from investigation_steps import TYPOLOGY_PROMPT  # noqa: E402
from investigator import PROMPT  # noqa: E402
from llm_client import LLMClient, configuration, read_env_file  # noqa: E402
from retrieval import Index  # noqa: E402
from risk_score import DEFAULT_INDEX, HybridRiskScore, sha256_file  # noqa: E402
from run_packet import DEFAULT_MODEL  # noqa: E402
from validation_scores import OutOfFoldRisk, validation_scores  # noqa: E402

SAMPLES = {split: _paths.ROOT / "data" / "evaluation" / "HI-Small-v2" / f"{split}.jsonl"
           for split in ("validation", "holdout")}
TRUTH = {"CYCLE": "cycle", "FAN-IN": "fan_in", "FAN-OUT": "fan_out"}
RULE_ORDER = (("CYCLE", "cycle"), ("FAN_IN", "fan_in"), ("FAN_OUT", "fan_out"))
ANSWERS = {"cycle", "fan_in", "fan_out", "repeat_cash", "other"}
UNAVAILABLE = {"auth", "configuration", "quota"}


def truth(pattern):
    return TRUTH.get(pattern, "other")


def rule_mapping(context, target):
    found = {row["ruleId"] for row in context["findings"] if target in row["evidenceTxIds"]}
    return next((pattern for rule, pattern in RULE_ORDER if rule in found), "other")


def scored(choice, strict=False):
    if choice == "repeat_cash":
        return None if strict else "other"
    return choice if choice in ANSWERS else None


def run_case(runner, alert):
    started = time.perf_counter()
    state = runner.invoke(initial_state(alert), {"recursion_limit": RECURSION_LIMIT})
    held = state.get("hold") or {}
    investigation = state.get("investigation") or {}
    decisions = investigation.get("decisions", [])
    typology = state.get("typology") or {}
    return {"gateReason": (state.get("gate") or {}).get("reasonCode"), "route": state.get("route"),
            "status": state["status"], "holdNode": held.get("node"), "holdReason": held.get("reasonCode"),
            "errorClass": held.get("errorClass"),
            "investigated": bool(decisions),
            "suspicious": (sum(row["status"] == "suspicious" for row in decisions[-1]["checklist"])
                           if decisions else None),
            "choice": typology.get("choice") if typology else ("uncertain" if held.get("reasonCode") == "typology_uncertain" else None),
            "typologyFactIds": typology.get("factIds"),
            "draftVerified": (state.get("verification") or {}).get("valid") is True,
            "llmCalls": state["budget"]["llmCalls"], "costUsd": state["budget"]["costUsd"],
            "seconds": round(time.perf_counter() - started, 1)}


def mcnemar(rows, a, b):
    """Exact two-sided McNemar: alerts where only a is right vs only b is right."""
    only_a = sum(row[a] and not row[b] for row in rows)
    only_b = sum(row[b] and not row[a] for row in rows)
    n = only_a + only_b
    if n == 0:
        return {"onlyFirst": 0, "onlySecond": 0, "p": 1.0}
    tail = sum(math.comb(n, k) for k in range(0, min(only_a, only_b) + 1)) / 2 ** n
    return {"onlyFirst": only_a, "onlySecond": only_b, "p": round(min(1.0, 2 * tail), 4)}


def summarize(rows):
    n = len(rows)
    answered = [row for row in rows if scored(row["run"]["choice"]) is not None]
    for row in rows:
        row["agentRight"] = scored(row["run"]["choice"]) == row["truth"]
        row["agentRightStrict"] = scored(row["run"]["choice"], strict=True) == row["truth"]
        row["otherRight"] = row["truth"] == "other"
        row["ruleRight"] = row["ruleMapping"] == row["truth"]
    def acc(key, group=rows):
        k = sum(row[key] for row in group)
        return {"correct": k, "n": len(group), "accuracy": round(k / len(group), 4) if group else None,
                "ci": wilson(k, len(group))}
    three = [row for row in rows if row["truth"] != "other"]
    confusion = {}
    for row in rows:
        confusion.setdefault(row["pattern"], {})
        key = str(row["run"]["choice"])
        confusion[row["pattern"]][key] = confusion[row["pattern"]].get(key, 0) + 1
    by_path = {}
    for row in rows:
        path = "fast_track" if not row["run"]["investigated"] else "investigated"
        bucket = by_path.setdefault(path, {"n": 0, "answered": 0, "agentRight": 0, "ruleRight": 0})
        bucket["n"] += 1
        bucket["answered"] += scored(row["run"]["choice"]) is not None
        bucket["agentRight"] += row["agentRight"]
        bucket["ruleRight"] += row["ruleRight"]
    system = acc("agentRight")
    good = (system["accuracy"] is not None and system["accuracy"] >= 0.6
            and system["correct"] > sum(row["otherRight"] for row in rows)
            and system["correct"] > sum(row["ruleRight"] for row in rows))
    values = lambda key: sorted(row["run"][key] for row in rows)  # noqa: E731
    return {
        "system": system, "systemStrict": acc("agentRightStrict"),
        "coverage": {"answered": len(answered), "n": n, "share": round(len(answered) / n, 4) if n else None},
        "answeredAccuracy": acc("agentRight", answered),
        "alwaysOther": acc("otherRight"), "ruleMapping": acc("ruleRight"),
        "ruleMappingOnAnswered": acc("ruleRight", answered), "alwaysOtherOnAnswered": acc("otherRight", answered),
        "threeTypes": {"agent": acc("agentRight", three), "ruleMapping": acc("ruleRight", three)},
        "mcnemar": {"agent_vs_alwaysOther": mcnemar(rows, "agentRight", "otherRight"),
                    "agent_vs_ruleMapping": mcnemar(rows, "agentRight", "ruleRight")},
        "preregisteredVerdict": "good" if good else "not_good",
        "confusion": confusion, "byPath": by_path,
        "outcomes": _count(f"{row['run']['status']}:{row['run']['holdReason'] or row['run']['choice']}" for row in rows),
        "llmCalls": {"mean": round(sum(values("llmCalls")) / n, 3), "max": values("llmCalls")[-1]} if n else None,
        "seconds": {"mean": round(sum(values("seconds")) / n, 1), "max": values("seconds")[-1]} if n else None,
        "costUsd": round(sum(values("costUsd")), 4) if n else 0,
    }


def _count(values):
    out = {}
    for value in values:
        out[value] = out.get(value, 0) + 1
    return dict(sorted(out.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rag-service", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--mode", choices=("offline", "openai"), default="offline")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--max-cost", type=float, default=1.0)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--split", choices=tuple(SAMPLES), default="holdout",
                        help="validation for development (out-of-fold risk scores), holdout to check once")
    args = parser.parse_args()
    sample = SAMPLES[args.split]
    live = args.mode == "openai"
    env = read_env_file(args.env_file) if args.env_file else None
    key, model = configuration(env) if live else ("", "")
    if live and not key:
        parser.error("openai mode needs OPENAI_API_KEY (--env-file)")
    client = LLMClient(env=env if live else {}, model=(model or DEFAULT_MODEL) if live else None)
    tools = AgentTools(Index(args.corpus))
    config = load_gate_config()
    stamp = {"experiment": f"typology-{args.split}-v2", "split": args.split, "commit": git_head(), "scriptSha256": sha256_file(__file__),
             "gateConfig": config["version"], "gateConfigSha256": sha256_file(CONFIG_PATH),
             "investigatorPromptSha256": hashlib.sha256(PROMPT.encode("utf-8")).hexdigest(),
             "typologyPromptSha256": hashlib.sha256(TYPOLOGY_PROMPT.encode("utf-8")).hexdigest(),
             "corpusFileSha256": sha256_file(args.corpus), "ragService": str(args.rag_service),
             "sampleSha256": sha256_file(sample), "model": client.model if live else None, "mode": args.mode,
             "planSha256": sha256_file(args.plan) if args.plan else None, "judge": False}
    progress_path = args.output.with_suffix(".progress.jsonl")
    done = {}
    if progress_path.exists():
        lines = progress_path.read_text(encoding="utf-8").splitlines()
        if json.loads(lines[0]) != stamp:
            raise SystemExit("progress file belongs to a different setup")
        done = {json.loads(line)["txId"]: json.loads(line)["result"] for line in lines[1:]}
    else:
        progress_path.write_text(json.dumps(stamp, ensure_ascii=False) + "\n", encoding="utf-8")

    cases = [json.loads(line) for line in sample.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows, alerts, unflagged = [], {}, {}
    # Validation alerts are scored by models that did not see them, as in the gate's tuning.
    with (closing(HybridRiskScore()) if args.split == "holdout" else nullcontext(OutOfFoldRisk(validation_scores()))) as risk:
        for case in cases:
            if case["expectedLabel"] != 1 or case["expectedPatternType"] == "UNMAPPED":
                continue
            graph = case["graph"]
            alert = {"graph": graph, "ruleResult": alert_rule_result(graph)}
            first = alert_context(initial_state(alert))
            if "status" in first or not first["alertContext"]["flagged"]:
                unflagged[case["expectedPatternType"]] = unflagged.get(case["expectedPatternType"], 0) + 1
                continue
            tx = graph["targetTxId"]
            rows.append({"txId": tx, "pattern": case["expectedPatternType"], "truth": truth(case["expectedPatternType"]),
                         "ruleMapping": rule_mapping(first["alertContext"], tx)})
            alerts[tx] = (alert, risk.score(alert))
            if args.limit and len(rows) >= args.limit:
                break
    print(f"{len(rows)} typed laundering alerts, unflagged {unflagged}", file=sys.stderr, flush=True)

    runner = build_graph(risk_source=FixedScores({tx: score for tx, (_, score) in alerts.items()}),
                         gate_config=config, llm_client=client, graph_source=ThreadIndexSource(DEFAULT_INDEX),
                         call_tool=tools.call, judge_enabled=False)
    pending = [row["txId"] for row in rows if row["txId"] not in done] if live else []
    spent, stopped = sum(result["costUsd"] for result in done.values()), None
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        for offset in range(0, len(pending), args.workers):
            if spent >= args.max_cost:
                stopped = f"cost cap ${args.max_cost} reached"
                break
            futures = {executor.submit(run_case, runner, alerts[tx][0]): tx for tx in pending[offset:offset + args.workers]}
            for future in as_completed(futures):
                tx, result = futures[future], future.result()
                done[tx] = result
                spent += result["costUsd"]
                with progress_path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"txId": tx, "result": result}, ensure_ascii=False) + "\n")
                if result["errorClass"] in UNAVAILABLE:
                    stopped = f"model unavailable ({result['holdReason']})"
            print(f"{len(done)}/{len(rows)} runs, ${spent:.4f}", file=sys.stderr, flush=True)
            if stopped:
                break
    complete = [row | {"run": done[row["txId"]]} for row in rows if row["txId"] in done]
    output = {**stamp, "alerts": len(rows), "unflagged": unflagged, "spentUsd": round(spent, 4), "stoppedEarly": stopped,
              "baselinesOnAll": {"alwaysOther": sum(row["truth"] == "other" for row in rows),
                                 "ruleMapping": sum(row["ruleMapping"] == row["truth"] for row in rows)},
              "results": summarize(complete) if complete else None, "rows": complete}
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({key: output[key] for key in ("alerts", "unflagged", "spentUsd", "stoppedEarly", "baselinesOnAll")},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
