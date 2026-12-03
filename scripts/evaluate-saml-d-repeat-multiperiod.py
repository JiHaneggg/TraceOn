"""Test the frozen repeat cash deposit rank adjustment in two unused SAML-D periods."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
from importlib import import_module
import json
from pathlib import Path

import polars as pl


history = import_module("evaluate-saml-d-history-signals")
pairs, saml, baseline, weights = history.pairs, history.saml, history.baseline, history.weights
SUITE = "saml_d_repeat_deposit_multiperiod_holdout_v1"
PERIODS = 2


def inputs(args):
    source_sha, model_sha, rule_sha = map(baseline.digest, (args.source_csv, args.model_freeze, args.rule_freeze))
    model = saml.read(args.model_freeze)
    if (model["provenance"]["v2FrozenSha256"] != rule_sha
            or any(baseline.digest(saml.ROOT / path) != checksum
                   for path, checksum in model["provenance"]["codeSha256"].items())):
        raise ValueError("Pinned scoring code or rule freeze changed")
    earlier, hashes, windows, development = history.load_prior(args, source_sha, model_sha, rule_sha)
    comparison_dir = args.comparison_dir
    comparison, comparison_sha = pairs.sealed_sample(comparison_dir / "sample.json")
    report = saml.read(comparison_dir / "protocol.json")
    if (comparison["protocolSha256"] != baseline.digest(comparison_dir / "protocol.json")
            or comparison["sourceSha256"] != source_sha or report["sourceSha256"] != source_sha
            or report["priorSampleSha256"] != hashes or report["modelFreezeSha256"] != model_sha
            or report["ruleFreezeSha256"] != rule_sha
            or report["endExclusive"] > windows[0][0]
            or any(not report["start"] <= row["asOf"] < report["endExclusive"] for row in comparison["cases"])):
        raise ValueError("Most recent comparison sample differs from the pinned source or prior periods")
    prior_history_starts = [earlier[0]["historyFrom"], development["historyFrom"], report["historyFrom"],
                            *(saml.read(path / "protocol.json")["historyFrom"]
                              for path in (args.repeat_dir, args.new_pair_dir))]
    end = min(map(datetime.fromisoformat, prior_history_starts))
    days = timedelta(days=pairs.SAMPLE_DAYS)
    periods = []
    for i in range(PERIODS, 0, -1):
        start = end - i * days
        periods.append({"start": start.isoformat(), "endExclusive": (start + days).isoformat(),
                        "historyFrom": (start - timedelta(days=saml.LOOKBACK_DAYS)).isoformat()})
    protocol = {
        "suite": SUITE, "sourceSha256": source_sha, "modelFreezeSha256": model_sha, "ruleFreezeSha256": rule_sha,
        "priorSampleSha256": [*hashes, comparison_sha],
        "priorPeriods": [[report["start"], report["endExclusive"]], *windows],
        "periods": periods, "samplingSeed": baseline.SEED, "rankTieSeed": weights.TIE_SEED,
        "selectionPolicy": "two 28-day periods immediately before the earliest input history of a prior evaluation",
        "exclusions": "prior targets, directed pairs of prior samples, development Cash Deposit pairs, and directed pairs selected in the first new period",
        "sampleSizePerPeriod": {"positive": pairs.POSITIVES, "normal": pairs.NORMALS},
        "historyDays": saml.LOOKBACK_DAYS, "reviewBudgetPerPeriod": weights.PRIMARY_BUDGET, "reserve": saml.RESERVE,
        "repeatDeposit": {"paymentType": saml.PAYMENT, "minimumIncludingTarget": saml.MINIMUM_COUNT,
                          "sameDirectedPair": True, "strictlyEarlier": True},
        "rankingPolicy": "replace lowest selected ranks with the highest base-ranked qualifying repeats outside the review set",
    }
    return model, [*earlier, comparison], development, protocol


def select_sample(source, data, excluded_ids, excluded_pairs, period, protocol_sha):
    target_data = saml.date_slice(data, datetime.fromisoformat(period["start"]),
                                 datetime.fromisoformat(period["endExclusive"]))
    overlapping = target_data.select("sourceRow", *saml.PAIR).join(excluded_pairs, on=saml.PAIR, how="inner")
    omitted = excluded_ids | {saml.transaction_id(row) for row in overlapping["sourceRow"]}
    selected, population, sizes = baseline.select_targets(
        source, period["start"], period["endExclusive"], omitted, set(), holdout=False,
        positives=pairs.POSITIVES, normals=pairs.NORMALS)
    chosen = {row["txId"] for row in selected}
    if (Counter(row["isLaundering"] for row in selected) != {"1": pairs.POSITIVES, "0": pairs.NORMALS}
            or len(chosen) != pairs.POSITIVES + pairs.NORMALS or chosen & omitted):
        raise ValueError("New period did not satisfy the locked size and target exclusions")
    raw = target_data.filter(pl.col("sourceRow").is_in(
        [int(key.removeprefix("SAML-")) for key in sorted(chosen)]))
    directed_pairs = raw.select(*saml.PAIR).unique()
    if raw.height != len(chosen) or directed_pairs.join(excluded_pairs, on=saml.PAIR, how="inner").height:
        raise ValueError("A selected directed pair was previously used")
    packet = {"suite": SUITE, "protocolSha256": protocol_sha, **period, "population": population, "sampleSizes": sizes,
              "excludedTargets": len(omitted), "excludedDirectedPairs": excluded_pairs.height,
              "priorTargetOverlap": 0, "priorDirectedPairOverlap": 0,
              "cases": [{"targetTxId": row["txId"], "asOf": row["timestamp"], "expectedLabel": int(row["isLaundering"]),
                         "expectedPatternType": row["patternType"], "samplingWeight": row["samplingWeight"]}
                        for row in selected]}
    return packet, chosen, directed_pairs


def evaluate(source, data, packet, model, config, protocol):
    cases, observations = pairs.score_cases(source, packet, model, config, packet)
    if any(row["pairStatus"] == "history_incomplete" for row in observations):
        raise ValueError("The selected target is missing required source history")
    evidence = [saml.repeat_evidence(source, row["target"]) for row in observations]
    signal = {i for i, rows in enumerate(evidence) if rows}
    tie, scores = weights.rank_inputs(cases, observations, [{"flagged": None}] * len(cases))
    order = sorted(range(len(cases)), key=lambda i: (-scores["ruleMl"][i], tie[i]))
    budget = protocol["reviewBudgetPerPeriod"]
    current = set(order[:budget])
    adjusted = history.review_set(order, signal, budget, protocol["reserve"])
    gained, lost = adjusted - current, current - adjusted
    if len(adjusted) != budget or len(gained) != len(lost) or not gained <= signal - current:
        raise ValueError("Ranking changed the common budget or promoted an ineligible target")
    audited = history.verify_changed(data, gained | lost | signal, cases, observations, evidence)
    ledger = [{"targetTxId": cases[i]["targetTxId"], "asOf": cases[i]["asOf"], "baselineRank": rank,
               "ruleMlScore": str(scores["ruleMl"][i]), "repeatEvidenceTxIds": [row["txId"] for row in evidence[i]],
               "selectedByBaseline": i in current, "selectedWithRepeat": i in adjusted}
              for rank, i in enumerate(order, 1)]
    result = {"start": packet["start"], "endExclusive": packet["endExclusive"], "sampleSha256": saml.seal(packet),
              "baseline": saml.summarize(cases, current), "withRepeatDeposits": saml.summarize(cases, adjusted),
              "signalTargets": pairs.label_counts(cases, signal),
              "signalOutsideBudget": pairs.label_counts(cases, signal - current),
              "promoted": pairs.label_counts(cases, gained), "removed": pairs.label_counts(cases, lost),
              "promotedPositivePairs": history.account_pairs(
                  observations, {i for i in gained if cases[i]["expectedLabel"] == 1}),
              "targetCsvChecks": len(cases), "changedOrSignalCsvHistoryChecks": len(audited),
              "scoresSha256": saml.seal(ledger), "audited": audited}
    return result, ledger, cases, current, adjusted


def run(args):
    out = args.output_dir
    if out.exists():
        raise ValueError("Choose a new output directory")
    model, earlier, development, protocol = inputs(args)
    baseline.save(out / "protocol.json", protocol)
    protocol_sha = baseline.digest(out / "protocol.json")
    raw = saml.source_frame(args.source_csv)
    prior_ids, prior_pairs = pairs.previous_targets(raw, *earlier)
    start_dev, end_dev = map(datetime.fromisoformat, (development["start"], development["endExclusive"]))
    dev_pairs = (saml.date_slice(raw, start_dev, end_dev)
                 .filter((pl.col("Payment_type") == saml.PAYMENT) & (pl.col(saml.PAIR[0]) != pl.col(saml.PAIR[1])))
                 .select(*saml.PAIR).unique().collect(engine="streaming"))
    excluded_pairs = pl.concat([prior_pairs, dev_pairs]).unique()
    start = datetime.fromisoformat(protocol["periods"][0]["historyFrom"])
    end = datetime.fromisoformat(protocol["periods"][-1]["endExclusive"])
    data = saml.date_slice(raw, start, end).collect(engine="streaming")
    if data.is_empty() or data["Date"].min() != start.date().isoformat():
        raise ValueError("Source does not cover the first required history day")
    path = out / "saml-index.sqlite3"
    saml.index_slice(data, path, protocol["sourceSha256"])
    print(f"Indexed {data.height:,} rows. Freezing both samples before ranking.", flush=True)
    config = baseline.RuleConfig(**saml.read(args.rule_freeze)["selectedConfig"])
    with closing(baseline.SourceIndex(path)) as source:
        for i, period in enumerate(protocol["periods"], 1):
            packet, ids, directed_pairs = select_sample(source, data, prior_ids, excluded_pairs, period, protocol_sha)
            baseline.save(out / f"period-{i}-sample.json", {**packet, "sampleSha256": saml.seal(packet)})
            prior_ids |= ids
            excluded_pairs = pl.concat([excluded_pairs, directed_pairs]).unique()
        results, all_cases, before, after = [], [], set(), set()
        for i in range(1, PERIODS + 1):
            packet, _ = pairs.sealed_sample(out / f"period-{i}-sample.json")
            if packet["protocolSha256"] != protocol_sha:
                raise ValueError("The selected sample does not match the frozen protocol")
            result, ledger, cases, current, adjusted = evaluate(source, data, packet, model, config, protocol)
            baseline.save(out / f"period-{i}-scores.json", {"sampleSha256": result["sampleSha256"], "rows": ledger})
            before.update(len(all_cases) + j for j in current)
            after.update(len(all_cases) + j for j in adjusted)
            all_cases.extend(cases)
            results.append(result)
            print(f"Scored period {i} using the frozen rules and model.", flush=True)
    result = {"suite": SUITE, "protocolSha256": protocol_sha, "periods": results,
              "combined": {"baseline": saml.summarize(all_cases, before),
                           "withRepeatDeposits": saml.summarize(all_cases, after),
                           "promoted": pairs.label_counts(all_cases, after - before),
                           "removed": pairs.label_counts(all_cases, before - after)},
              "priorTargetOverlap": 0, "directedPairOverlap": 0, "modelCalls": 0}
    baseline.save(out / "result.json", result)
    print(json.dumps({**result, "periods": [{k: v for k, v in row.items() if k != "audited"} for row in results]}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source-csv", "cross-dir", "repeat-dir", "new-pair-dir", "development-dir", "comparison-dir",
                 "model-freeze", "rule-freeze", "output-dir"):
        parser.add_argument("--" + name, type=Path, required=True)
    run(parser.parse_args())


if __name__ == "__main__":
    main()
