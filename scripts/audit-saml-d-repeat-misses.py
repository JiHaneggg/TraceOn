"""Audit frozen SAML-D misses and replay broader graph caps at a fixed review budget."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
from importlib import import_module
import json
from pathlib import Path

import polars as pl

experiment = import_module("evaluate-saml-d-repeat-multiperiod")
baseline, pairs, saml, weights = experiment.baseline, experiment.pairs, experiment.saml, experiment.weights
CAPS = {"original": (50, 1000), "neighbors100": (100, 1000),
        "edges2000": (50, 2000), "both": (100, 2000)}


def replay_period(source, packet, saved, model, config, protocol):
    targets = [source.target(case["targetTxId"]) for case in packet["cases"]]
    activity = baseline.RecipientActivity(source)
    profiles = [activity.compare(target["txId"], expected_target=target) for target in targets]
    fit = model["variants"][saml.detector.replay_module.ML_VARIANT]["model"]
    repeats = [saml.repeat_evidence(source, target) for target in targets]
    signal = {i for i, evidence in enumerate(repeats) if evidence}
    cases, selections, reports, miss_rows = packet["cases"], {}, {}, {}
    budget = protocol["reviewBudgetPerPeriod"]
    for name, (neighbors, edges) in CAPS.items():
        graphs = [source.subgraph(target["txId"], hops=2, window_days=protocol["historyDays"],
                                  max_neighbors=neighbors, max_edges=edges) for target in targets]
        if any(graph["asOf"] != case["asOf"] or graph["windowStart"] < packet["historyFrom"]
               for graph, case in zip(graphs, cases, strict=True)):
            raise ValueError("The replay is outside the frozen transaction time or index coverage")
        for graph in graphs:
            graph["meta"].update(sourceScope="saml-d-offline-date-slice", sourceGraphComplete=False)
        rules = [saml.rule_score(graph, config) for graph in graphs]
        values = [baseline.features(graph, target, profile)
                  for graph, target, profile in zip(graphs, targets, profiles, strict=True)]
        scores = [{"rule": rule["ruleScore"], "ruleMl": baseline.combined_score(fit, value, rule["ruleScore"])}
                  for rule, value in zip(rules, values, strict=True)]
        scored_cases = [{**case, "graph": graph, "ruleFlagged": rule["flagged"]}
                        for case, graph, rule in zip(cases, graphs, rules, strict=True)]
        tie, rank_scores = weights.rank_inputs(scored_cases, scores, [{"flagged": None}] * len(cases))
        order = sorted(range(len(cases)), key=lambda i: (-rank_scores["ruleMl"][i], tie[i]))
        reviewed = experiment.history.review_set(order, signal, budget, protocol["reserve"])
        if len(reviewed) != budget:
            raise ValueError("A comparison did not preserve the review budget")
        selections[name] = reviewed
        if name == "original":
            original_cases = [{**case, "graph": {"asOf": graph["asOf"],
                               "meta": {"truncated": graph["meta"]["truncated"]}}}
                              for case, graph in zip(cases, graphs, strict=True)]
            ledger = [{"targetTxId": cases[i]["targetTxId"], "asOf": cases[i]["asOf"], "baselineRank": rank,
                       "ruleMlScore": str(rank_scores["ruleMl"][i]), "repeatEvidenceTxIds": [r["txId"] for r in repeats[i]],
                       "selectedByBaseline": rank <= budget, "selectedWithRepeat": i in reviewed}
                      for rank, i in enumerate(order, 1)]
            if ledger != saved["rows"]:
                raise ValueError("Replayed scores, ranks, or choices differ from the frozen result")
            miss_rows = {i: {"targetTxId": cases[i]["targetTxId"], "asOf": cases[i]["asOf"],
                             "patternType": cases[i]["expectedPatternType"], "repeatEligible": i in signal,
                             "variants": {}} for i in order if cases[i]["expectedLabel"] and i not in reviewed}
        original = selections["original"]
        for rank, i in enumerate(order, 1):
            if i not in miss_rows:
                continue
            graph, rule = graphs[i], rules[i]
            miss_rows[i]["variants"][name] = {
                "rankBeforeRepeatReserve": rank, "selected": i in reviewed, "truncated": graph["meta"]["truncated"],
                "transactions": len(graph["edges"]), "ruleScore": rule["ruleScore"], "features": values[i],
                "findings": {f["ruleId"]: f["evidenceTxIds"] for f in rule["findings"]}}
        reports[name] = {**saml.summarize(scored_cases, reviewed), "graphTransactions": sum(len(g["edges"]) for g in graphs),
                         "truncatedGraphs": sum(g["meta"]["truncated"] for g in graphs),
                         "promoted": pairs.label_counts(cases, reviewed - original),
                         "removed": pairs.label_counts(cases, original - reviewed)}
    return reports, selections, list(miss_rows.values()), original_cases


def read_source_rows(source, misses, history_window, raw):
    """Check full endpoint neighborhoods and expanded rule evidence against the CSV."""
    query = ("SELECT * FROM events WHERE (fromAccountKey=? OR toAccountKey=? OR fromAccountKey=? OR toAccountKey=?) "
             "AND timestamp>=? AND timestamp<=?")
    expected = {}
    clauses = []
    for miss in misses:
        target = source.target(miss["targetTxId"])
        since = (datetime.fromisoformat(target["timestamp"]) - history_window).isoformat(timespec="seconds")
        sender, receiver = target["fromAccountKey"], target["toAccountKey"]
        rows = list(source.db.execute(query, (sender, sender, receiver, receiver, since, target["timestamp"])))
        expected.update({row["sourceRow"]: dict(row) for row in rows})
        neighborhood = [sender.removeprefix("saml:"), receiver.removeprefix("saml:")]
        clauses.append(pl.col("timestamp").is_between(pl.lit(since), pl.lit(target["timestamp"])) &
                       (pl.col(saml.PAIR[0]).is_in(neighborhood) | pl.col(saml.PAIR[1]).is_in(neighborhood)))
        prior_cash = sum(row["fromAccountKey"] == sender and row["toAccountKey"] == receiver
                         and row["timestamp"] < target["timestamp"] and row["paymentFormat"] == saml.PAYMENT for row in rows)
        if miss["repeatEligible"] != (target["paymentFormat"] == saml.PAYMENT and sender != receiver
                                       and prior_cash >= saml.MINIMUM_COUNT - 1):
            raise ValueError("Cash history differs from the fixed repeat signal")
        miss.update(paymentFormat=target["paymentFormat"], samePairPriorCash=prior_cash,
                    endpointHistoryCount=len(rows))
    evidence_ids = {key for miss in misses for variant in miss["variants"].values()
                    for ids in variant["findings"].values() for key in ids}
    other = {int(key.removeprefix("SAML-")) for key in evidence_ids} - expected.keys()
    expected.update({row["sourceRow"]: dict(row) for i in sorted(other)
                     for row in source.db.execute("SELECT * FROM events WHERE txId=?", (saml.transaction_id(i),))})
    matching = raw.filter(pl.any_horizontal(clauses) | pl.col("sourceRow").is_in(sorted(other))).collect(engine="streaming")
    if set(matching["sourceRow"]) != set(expected) or other - expected.keys():
        raise ValueError("Original endpoint or rule evidence transaction IDs differ from the index")
    raw_fields = {"timestamp": "timestamp", "Amount": "recordedAmount", "Payment_type": "paymentFormat",
                  "Payment_currency": "paymentCurrency", "Received_currency": "receivingCurrency",
                  "Is_laundering": "isLaundering", "Laundering_type": "patternType"}
    for row in matching.iter_rows(named=True):
        found = expected[row["sourceRow"]]
        if (any((row[raw_key] or "") != found[key] for raw_key, key in raw_fields.items())
                or found["txId"] != saml.transaction_id(row["sourceRow"])
                or found["fromAccountKey"] != "saml:" + row[saml.PAIR[0]]
                or found["toAccountKey"] != "saml:" + row[saml.PAIR[1]]):
            raise ValueError("A transaction's recorded values differ from the raw CSV")
    return matching.height


def diagnose(misses):
    counts = Counter()
    for row in misses:
        original = row["variants"]["original"]
        alternatives = [value for key, value in row["variants"].items() if key != "original"]
        counts["originalTruncated"] += original["truncated"]
        counts["originalHadRuleFinding"] += bool(original["findings"])
        counts["hadAnyRuleFinding"] += any(value["findings"] for value in row["variants"].values())
        counts["addedFindingType"] += any(set(value["findings"]) - original["findings"].keys() for value in alternatives)
        counts["expandedRuleScoreChanged"] += any(value["ruleScore"] != original["ruleScore"] for value in alternatives)
        counts["expandedMlFeaturesChanged"] += any(value["features"] != original["features"] for value in alternatives)
        counts["selectedWithAnyCap"] += any(value["selected"] for value in alternatives)
        counts["eligibleRepeat"] += row["repeatEligible"]
    return dict(counts)


def run(args):
    locked = args.evaluation
    protocol, reference, model = (saml.read(path) for path in
                                  (locked / "protocol.json", locked / "verified-result.json", args.model_freeze))
    source_hash, model_hash, rule_hash = map(baseline.digest, (args.source_csv, args.model_freeze, args.rule_freeze))
    if (not reference["verifiedScoreReplay"] or not reference["weightedRecallIndependentlyChecked"]
            or reference["protocolSha256"] != baseline.digest(locked / "protocol.json")
            or (source_hash, model_hash, rule_hash) !=
            (protocol["sourceSha256"], protocol["modelFreezeSha256"], protocol["ruleFreezeSha256"])
            or any(baseline.digest(saml.ROOT / path) != checksum
                   for path, checksum in model["provenance"]["codeSha256"].items())):
        raise ValueError("Source, model, rule or scoring code changed")
    args.output.mkdir(parents=True, exist_ok=False)
    config = baseline.RuleConfig(**saml.read(args.rule_freeze)["selectedConfig"])
    baseline.save(args.output / "protocol.json", {"graphCaps": CAPS, "hops": 2, "historyDays": protocol["historyDays"],
                  "reviewBudgetPerPeriod": protocol["reviewBudgetPerPeriod"],
                  "parentProtocolSha256": baseline.digest(locked / "protocol.json"),
                  "parentResultSha256": baseline.digest(locked / "verified-result.json")})
    results, misses, all_cases, combined = [], [], [], {name: set() for name in CAPS}
    index = locked / "saml-index.sqlite3"
    with closing(baseline.SourceIndex(index)) as source:
        if dict(source.db.execute("SELECT key,value FROM metadata"))["sourceSha256"] != source_hash:
            raise ValueError("The source index belongs to a different CSV")
        for i, expected in enumerate(reference["periods"], 1):
            packet, checksum = pairs.sealed_sample(locked / f"period-{i}-sample.json")
            ledger = saml.read(locked / f"period-{i}-scores.json")
            if (checksum != ledger["sampleSha256"] or checksum != expected["sampleSha256"]
                    or saml.seal(ledger["rows"]) != expected["scoresSha256"]
                    or packet["protocolSha256"] != baseline.digest(locked / "protocol.json")):
                raise ValueError("Frozen sample or score ledger changed")
            metrics, chosen, cases_missed, period_cases = replay_period(source, packet, ledger, model, config, protocol)
            if len(cases_missed) != expected["withRepeatDeposits"]["fn"]:
                raise ValueError("Unexpected frozen miss count")
            for name, indices in chosen.items():
                combined[name].update(len(all_cases) + j for j in indices)
            all_cases.extend(period_cases)
            misses.extend(cases_missed)
            selections = {name: sorted(period_cases[j]["targetTxId"] for j in indices)
                          for name, indices in chosen.items()}
            results.append({"start": packet["start"], "endExclusive": packet["endExclusive"], "methods": metrics,
                            "sampleSha256": checksum, "selectedTargetTxIds": selections})
            print(f"Period {i} replayed. Auditing {len(cases_missed)} frozen misses.", flush=True)
        raw = saml.source_frame(args.source_csv)
        checked = read_source_rows(source, misses, timedelta(days=protocol["historyDays"]), raw)
    summaries = {name: {**saml.summarize(all_cases, selected),
                        "promoted": pairs.label_counts(all_cases, selected - combined["original"]),
                        "removed": pairs.label_counts(all_cases, combined["original"] - selected)}
                 for name, selected in combined.items()}
    result = {"suite": "saml_d_repeat_miss_diagnostic",
              "protocolSha256": baseline.digest(args.output / "protocol.json"),
              "periods": results, "combined": summaries,
              "missCount": len(misses), "counts": diagnose(misses),
              "missesByTypology": dict(Counter(row["patternType"] for row in misses)),
              "originalCsvRowsChecked": checked, "misses": misses, "modelCalls": 0}
    baseline.save(args.output / "result.json", result)
    print(json.dumps({key: value for key, value in result.items() if key not in {"misses", "periods"}}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("evaluation", "source-csv", "model-freeze", "rule-freeze", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    run(parser.parse_args())
