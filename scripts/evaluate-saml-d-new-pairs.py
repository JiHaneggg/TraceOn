"""Evaluate the IBM seven-day account-pair reserve on a fresh SAML-D period."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
from importlib import import_module
import json
from pathlib import Path

import polars as pl

saml = import_module('evaluate-saml-d-repeat-deposits')
baseline, detector, weights = saml.baseline, saml.detector, saml.weights
HISTORY_DAYS, RESERVE, SAMPLE_DAYS = 7, 10, 28
POSITIVES, NORMALS = 100, 150
SUITE = 'traceon_saml_d_directed_pair_reserve_v1'


def sealed_sample(path):
    sample = saml.read(path)
    checksum = sample.pop('sampleSha256')
    if saml.seal(sample) != checksum:
        raise ValueError('A previous sample differs from its seal')
    return sample, checksum


def previous_targets(raw, *samples):
    expected = {}
    for sample in samples:
        if len(sample['cases']) != POSITIVES + NORMALS:
            raise ValueError('Earlier sample size is unexpected')
        for entry in sample['cases']:
            key = entry.get('graph', entry)['targetTxId']
            as_of = entry.get('graph', entry)['asOf']
            if key in expected:
                raise ValueError('Earlier samples overlap')
            expected[key] = (as_of, str(entry['expectedLabel']))
    rows = raw.filter(pl.col('sourceRow').is_in(
        [int(key.removeprefix('SAML-')) for key in expected])).collect(engine='streaming')
    resolved = {saml.transaction_id(row['sourceRow']): (row['timestamp'], row['Is_laundering'])
                for row in rows.iter_rows(named=True)}
    if resolved != expected:
        raise ValueError('Earlier targets differ from the source CSV')
    return set(expected), rows.select(*saml.PAIR).unique()


def pair_status(source, target, since, history_start):
    if target['fromAccountKey'] == target['toAccountKey']:
        return 'self_transfer'
    if since < history_start:
        return 'history_incomplete'
    row = source.db.execute(
        'SELECT timestamp FROM events WHERE fromAccountKey=? AND toAccountKey=? AND timestamp>=? '
        'AND timestamp<=? AND txId<>? ORDER BY timestamp DESC,txId DESC LIMIT 1',
        (target['fromAccountKey'], target['toAccountKey'], since, target['timestamp'], target['txId'])).fetchone()
    if row is None:
        return 'no_prior_pair_in_window'
    return 'same_timestamp_ambiguous' if row['timestamp'] == target['timestamp'] else 'prior_pair_present'


def label_counts(cases, indices):
    labels = Counter(cases[i]['expectedLabel'] for i in indices)
    return {'positive': labels[1], 'normal': labels[0]}


def verify_csv(data, cases, observations, promoted):
    ids = {int(case['targetTxId'].removeprefix('SAML-')) for case in cases}
    matched = data.filter(pl.col('sourceRow').is_in(sorted(ids)))
    by_id = {saml.transaction_id(row['sourceRow']): row for row in matched.iter_rows(named=True)}
    if len(by_id) != len(cases):
        raise ValueError('Some new targets are missing from the original CSV')
    for case, observation in zip(cases, observations, strict=True):
        row = by_id[case['targetTxId']]
        target = observation['target']
        if (row['timestamp'] != target['timestamp'] or row['Is_laundering'] != str(case['expectedLabel'])
                or 'saml:' + row[saml.PAIR[0]] != target['fromAccountKey']
                or 'saml:' + row[saml.PAIR[1]] != target['toAccountKey']
                or row['Payment_type'] != target['paymentFormat']
                or row['Payment_currency'] != target['paymentCurrency']
                or row['Received_currency'] != target['receivingCurrency']):
            raise ValueError('New target values did not match the raw CSV')
    for i in promoted:
        case = cases[i]
        row = by_id[case['targetTxId']]
        prior_or_tied = data.filter(
            (pl.col(saml.PAIR[0]) == row[saml.PAIR[0]]) & (pl.col(saml.PAIR[1]) == row[saml.PAIR[1]])
            & pl.col('timestamp').is_between(pl.lit(case['graph']['windowStart']), pl.lit(row['timestamp']), closed='both')
            & (pl.col('sourceRow') != row['sourceRow']))
        if prior_or_tied.height:
            raise ValueError('A promoted pair has a prior or same-timestamp record in the raw CSV')
    return by_id


def score_cases(source, packet, model, config, protocol):
    cases, observations = [], []
    activity = baseline.RecipientActivity(source)
    fit = model['variants'][detector.replay_module.ML_VARIANT]['model']
    for item in packet['cases']:
        key = item['targetTxId']
        graph = source.subgraph(key, hops=2, window_days=HISTORY_DAYS)
        graph['meta'].update(sourceScope='saml-d-offline-date-slice', sourceGraphComplete=False)
        target = source.target(key)
        if graph['asOf'] != item['asOf'] or graph['asOf'] != target['timestamp']:
            raise ValueError('Source graph differs from the sampled transaction or time')
        rule = saml.rule_score(graph, config)
        values = baseline.features(graph, target, activity.compare(key, expected_target=target))
        score = baseline.combined_score(fit, values, rule['ruleScore'])
        status = pair_status(source, target, graph['windowStart'], protocol['historyFrom'])
        cases.append({**item, 'graph': graph, 'ruleFlagged': rule['flagged']})
        observations.append({'rule': rule['ruleScore'], 'ruleMl': score, 'target': target, 'pairStatus': status})
    return cases, observations


def evaluate(source, packet, model, config, protocol, data):
    cases, observations = score_cases(source, packet, model, config, protocol)
    tie, values = weights.rank_inputs(cases, observations, [{'flagged': None}] * len(cases))
    order = sorted(range(len(cases)), key=lambda i: (-values['ruleMl'][i], tie[i]))
    budget = protocol['reviewBudget']
    old = set(order[:budget])
    unalerted = {i for i, case in enumerate(cases) if not case['ruleFlagged']}
    pool = {i for i in unalerted if observations[i]['pairStatus'] == 'no_prior_pair_in_window'}
    promoted = [i for i in order[budget:] if i in pool][:RESERVE]
    new = set(order[:budget - len(promoted)]) | set(promoted)
    if len(old) != budget or len(new) != budget or any(row['pairStatus'] == 'history_incomplete' for row in observations):
        raise ValueError('The fixed review budget or seven-day history requirement failed')
    verify_csv(data, cases, observations, promoted)
    changes = [{'targetTxId': cases[i]['targetTxId'], 'asOf': cases[i]['asOf'],
                'baselineRank': rank, 'move': 'promoted' if i in new else 'removed',
                'expectedLabel': cases[i]['expectedLabel'], 'expectedPatternType': cases[i]['expectedPatternType'],
                'ruleFlagged': cases[i]['ruleFlagged'], **observations[i]}
               for rank, i in enumerate(order, 1) if i in old ^ new]
    return {'suite': SUITE, 'sampleSha256': saml.seal(packet), 'caseCount': len(cases),
            'reviewBudget': budget, 'requestedReserve': RESERVE, 'effectiveReserve': len(promoted),
            'start': protocol['start'], 'endExclusive': protocol['endExclusive'],
            'baseline': saml.summarize(cases, old), 'newPairReserve10': saml.summarize(cases, new),
            'changedCasesVerified': len(changes), 'targetsVerifiedAgainstCsv': len(cases),
            'promotedHistoriesVerifiedAgainstCsv': len(promoted),
            'priorTargetOverlap': packet['priorTargetOverlap'], 'priorDirectedPairOverlap': packet['priorDirectedPairOverlap'],
            'pairStatuses': dict(Counter(row['pairStatus'] for row in observations)),
            'v2Unalerted': label_counts(cases, unalerted), 'newPairBelowCutoff': label_counts(cases, pool - old),
            'promoted': label_counts(cases, new - old), 'removed': label_counts(cases, old - new),
            'changedCases': changes, 'modelCalls': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('source-csv', 'previous-cross-sample', 'previous-repeat-sample', 'previous-repeat-protocol',
                'model-freeze', 'rule-freeze', 'output-dir'):
        parser.add_argument('--' + arg, type=Path, required=True)
    args = parser.parse_args()
    out = args.output_dir
    if out.exists():
        parser.error('Use a new output directory')
    cross, cross_sha = sealed_sample(args.previous_cross_sample)
    repeat, repeat_sha = sealed_sample(args.previous_repeat_sample)
    earlier = saml.read(args.previous_repeat_protocol)
    source_sha = baseline.digest(args.source_csv)
    model = saml.read(args.model_freeze)
    model_sha = baseline.digest(args.model_freeze)
    rule_sha = baseline.digest(args.rule_freeze)
    if (cross['sourceSha256'] != source_sha or earlier['sourceSha256'] != source_sha
            or earlier['previousSampleSha256'] != cross_sha
            or baseline.digest(args.previous_repeat_protocol) != repeat['protocolSha256']
            or earlier['modelFreezeSha256'] != model_sha or earlier['ruleFreezeSha256'] != rule_sha
            or model['provenance']['v2FrozenSha256'] != rule_sha
            or any(baseline.digest(saml.ROOT / p) != checksum for p, checksum in model['provenance']['codeSha256'].items())):
        raise ValueError('Earlier experiments, source and pinned IBM scoring are inconsistent')
    end = datetime.fromisoformat(earlier['start'])
    start = end - timedelta(days=SAMPLE_DAYS)
    history_start = start - timedelta(days=HISTORY_DAYS)
    if end.isoformat() > cross['sampleStart']:
        raise ValueError('The new sample period overlaps a previous experiment')
    protocol = {'suite': SUITE, 'sourceSha256': source_sha, 'modelFreezeSha256': model_sha, 'ruleFreezeSha256': rule_sha,
                'previousSampleSha256': [cross_sha, repeat_sha], 'start': start.isoformat(), 'endExclusive': end.isoformat(),
                'historyFrom': history_start.isoformat(), 'lookbackDays': HISTORY_DAYS, 'graphHops': 2,
                'samplingSeed': baseline.SEED, 'rankTieSeed': weights.TIE_SEED, 'reviewBudget': weights.PRIMARY_BUDGET,
                'reserve': RESERVE, 'sampleSize': {'positive': POSITIVES, 'normal': NORMALS},
                'rule': 'unalerted by V2, no prior same-direction pair in seven days, self and same-timestamp ties excluded',
                'slotSelection': 'highest baseline scores outside the top 175 replace an equal number of bottom-ranked selections'}
    baseline.save(out / 'protocol.json', protocol)
    raw = saml.source_frame(args.source_csv)
    first_date = raw.select(pl.col('Date').min()).collect(engine='streaming').item()
    if first_date >= history_start.date().isoformat():
        raise ValueError('The source does not cover the start of the required seven-day history')
    old_ids, old_pairs = previous_targets(raw, cross, repeat)
    data = saml.date_slice(raw, history_start, end).collect(engine='streaming')
    previously_used = data.filter(pl.col('timestamp') >= protocol['start']).join(old_pairs, on=saml.PAIR, how='inner')
    excluded = old_ids | {saml.transaction_id(row) for row in previously_used.get_column('sourceRow')}
    index = out / 'saml-index.sqlite3'
    saml.index_slice(data, index, source_sha)
    print(f'Indexed {data.height:,} rows including the seven-day history', flush=True)
    config = baseline.RuleConfig(**saml.read(args.rule_freeze)['selectedConfig'])
    with closing(baseline.SourceIndex(index)) as source:
        rows, population, sizes = baseline.select_targets(source, protocol['start'], protocol['endExclusive'], excluded,
                                                            set(), holdout=False, positives=POSITIVES, normals=NORMALS)
        if (Counter(row['isLaundering'] for row in rows) != {'1': POSITIVES, '0': NORMALS}
                or len({row['txId'] for row in rows}) != POSITIVES + NORMALS
                or any(row['txId'] in excluded for row in rows)):
            raise ValueError('The sample did not meet the frozen size and exclusion rules')
        selected_ids = [int(row['txId'].removeprefix('SAML-')) for row in rows]
        if data.filter(pl.col('sourceRow').is_in(selected_ids)).join(old_pairs, on=saml.PAIR, how='inner').height:
            raise ValueError('A prior directed account pair entered the sample')
        packet = {'suite': SUITE, 'protocolSha256': baseline.digest(out / 'protocol.json'), 'population': population,
                  'sampleSizes': sizes, 'priorTargetOverlap': 0, 'priorDirectedPairOverlap': 0,
                  'excludedPriorDirectedPairs': old_pairs.height, 'indexedSourceRows': data.height,
                  'cases': [{'targetTxId': row['txId'], 'expectedLabel': int(row['isLaundering']),
                             'expectedPatternType': row['patternType'], 'samplingWeight': row['samplingWeight'],
                             'asOf': row['timestamp']} for row in rows]}
        baseline.save(out / 'sample.json', {**packet, 'sampleSha256': saml.seal(packet)})
        result = evaluate(source, packet, model, config, protocol, data)
    baseline.save(out / 'result.json', result)
    print(json.dumps({k: v for k, v in result.items() if k != 'changedCases'}))


if __name__ == '__main__':
    main()
