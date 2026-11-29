"""Compare two frozen SAML-D history signals and their union at one review budget."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
from importlib import import_module
import json
from pathlib import Path

import polars as pl

pairs = import_module('evaluate-saml-d-new-pairs')
saml, baseline, weights = pairs.saml, pairs.baseline, pairs.weights

SUITE = 'traceon_saml_d_history_signal_comparison_v1'
METHODS = ('ruleMl', 'repeatDeposits', 'newDirectedPair', 'eitherSignal')


def load_prior(args, source_sha, model_sha, rule_sha):
    earlier, hashes = [], []
    for directory in (args.cross_dir, args.repeat_dir, args.new_pair_dir):
        sample, checksum = pairs.sealed_sample(directory / 'sample.json')
        if sample['protocolSha256'] != baseline.digest(directory / 'protocol.json'):
            raise ValueError('Previous selection protocol does not match its sealed sample')
        earlier.append(sample)
        hashes.append(checksum)
    cross, repeat, new_pair = earlier
    repeat_protocol, pair_protocol, development, candidate = (
        saml.read(path) for path in (args.repeat_dir / 'protocol.json', args.new_pair_dir / 'protocol.json',
                                    args.development_dir / 'protocol.json', args.development_dir / 'candidate.json'))
    if (any(p['sourceSha256'] != source_sha for p in (cross, repeat_protocol, pair_protocol, development))
            or repeat_protocol['previousSampleSha256'] != hashes[0]
            or pair_protocol['previousSampleSha256'] != hashes[:2]
            or development['previousSampleSha256'] != hashes[0]
            or repeat_protocol['developmentCandidateSha256'] != baseline.digest(args.development_dir / 'candidate.json')
            or any(p['modelFreezeSha256'] != model_sha or p['ruleFreezeSha256'] != rule_sha
                   for p in (repeat_protocol, pair_protocol))
            or candidate['paymentType'] != saml.PAYMENT
            or candidate['lookbackMinutes'] != saml.LOOKBACK_DAYS * 1440
            or candidate['minimumDepositCountIncludingTarget'] != saml.MINIMUM_COUNT
            or candidate['requireSameDirectedPair'] is not True
            or candidate['includeOnlyStrictlyPriorHistory'] is not True):
        raise ValueError('A previous sample or established signal differs from the frozen inputs')
    windows = [(cross['sampleStart'], cross['sampleEndExclusive']),
               (repeat_protocol['start'], repeat_protocol['endExclusive']),
               (pair_protocol['start'], pair_protocol['endExclusive']),
               (development['start'], development['endExclusive'])]
    for sample, (start, end) in zip(earlier, windows[:3], strict=True):
        times = [row.get('graph', row)['asOf'] for row in sample['cases']]
        if not all(start <= stamp < end for stamp in times):
            raise ValueError('Prior target is outside its declared sample window')
    windows = sorted(windows)
    if any(left[1] > right[0] for left, right in zip(windows, windows[1:])):
        raise ValueError('The prior target periods are inconsistent')
    return earlier, hashes, windows, development


def select_sample(raw, source, older, development, data, protocol, out):
    prior_ids, prior_pairs = pairs.previous_targets(raw, *older)
    start_dev, end_dev = map(datetime.fromisoformat, (development['start'], development['endExclusive']))
    development_pairs = (saml.date_slice(raw, start_dev, end_dev)
                         .filter((pl.col('Payment_type') == saml.PAYMENT)
                                 & (pl.col(saml.PAIR[0]) != pl.col(saml.PAIR[1])))
                         .select(*saml.PAIR).unique().collect(engine='streaming'))
    excluded_pairs = pl.concat([prior_pairs, development_pairs]).unique()
    overlapping = data.filter(pl.col('timestamp') >= protocol['start']).join(excluded_pairs, on=saml.PAIR, how='inner')
    excluded_ids = prior_ids | {saml.transaction_id(row) for row in overlapping.get_column('sourceRow')}
    selected, population, sizes = baseline.select_targets(
        source, protocol['start'], protocol['endExclusive'], excluded_ids, set(), holdout=False,
        positives=pairs.POSITIVES, normals=pairs.NORMALS)
    selected_ids = {row['txId'] for row in selected}
    if (Counter(row['isLaundering'] for row in selected) != {'1': pairs.POSITIVES, '0': pairs.NORMALS}
            or len(selected_ids) != pairs.POSITIVES + pairs.NORMALS or selected_ids & excluded_ids):
        raise ValueError('New sample did not satisfy the fixed size or prior exclusions')
    picked = data.filter(pl.col('sourceRow').is_in([int(key.removeprefix('SAML-')) for key in sorted(selected_ids)]))
    if picked.height != len(selected_ids) or picked.join(excluded_pairs, on=saml.PAIR, how='inner').height:
        raise ValueError('Selected raw rows contain a prior directed pair')
    packet = {'suite': SUITE, 'protocolSha256': baseline.digest(out / 'protocol.json'), 'sourceSha256': protocol['sourceSha256'],
              'indexedRows': data.height, 'population': population, 'sampleSizes': sizes,
              'excludedPriorTargets': len(prior_ids), 'excludedPriorSamplePairs': prior_pairs.height,
              'excludedDevelopmentPairs': development_pairs.height, 'excludedUniquePairs': excluded_pairs.height,
              'priorTargetOverlap': 0, 'priorDirectedPairOverlap': 0,
              'cases': [{'targetTxId': row['txId'], 'asOf': row['timestamp'], 'expectedLabel': int(row['isLaundering']),
                         'expectedPatternType': row['patternType'], 'samplingWeight': row['samplingWeight']} for row in selected]}
    baseline.save(out / 'sample.json', {**packet, 'sampleSha256': saml.seal(packet)})


def review_set(order, pool, budget, reserve):
    promoted = [i for i in order[budget:] if i in pool][:reserve]
    return set(order[:budget - len(promoted)]) | set(promoted)


def account_pairs(observations, indices):
    return len({(observations[i]['target']['fromAccountKey'], observations[i]['target']['toAccountKey']) for i in indices})


def evaluate(source, packet, model, config, protocol):
    cases, observations = pairs.score_cases(source, packet, model, config, protocol)
    if any(row['pairStatus'] == 'history_incomplete' for row in observations):
        raise ValueError('A sample target lacks a full seven-day source window')
    repeat_evidence = [saml.repeat_evidence(source, row['target']) for row in observations]
    repeat = {i for i, evidence in enumerate(repeat_evidence) if evidence}
    new_pair = {i for i, row in enumerate(observations)
                if not cases[i]['ruleFlagged'] and row['pairStatus'] == 'no_prior_pair_in_window'}
    if repeat & new_pair:
        raise ValueError('A prior-free pair cannot simultaneously have earlier cash deposits')
    pools = {'ruleMl': set(), 'repeatDeposits': repeat, 'newDirectedPair': new_pair, 'eitherSignal': repeat | new_pair}
    tie, values = weights.rank_inputs(cases, observations, [{'flagged': None}] * len(cases))
    order = sorted(range(len(cases)), key=lambda i: (-values['ruleMl'][i], tie[i]))
    budget = protocol['reviewBudget']
    initial = set(order[:budget])
    picked = {name: review_set(order, pool, budget, protocol['reserve']) for name, pool in pools.items()}
    results, changed = {}, set()
    for name, chosen in picked.items():
        promoted, removed = chosen - initial, initial - chosen
        if len(chosen) != budget or len(promoted) != len(removed) or not promoted <= pools[name] - initial:
            raise ValueError('A method changed the common budget or selected an ineligible replacement')
        changed.update(promoted | removed)
        gained = {i for i in promoted if cases[i]['expectedLabel'] == 1}
        lost = {i for i in removed if cases[i]['expectedLabel'] == 1}
        results[name] = {**saml.summarize(cases, chosen), 'reassigned': len(promoted),
                         'eligibleOutsideBaseline': pairs.label_counts(cases, pools[name] - initial),
                         'promoted': pairs.label_counts(cases, promoted), 'removed': pairs.label_counts(cases, removed),
                         'promotedPositivePairs': account_pairs(observations, gained),
                         'removedPositivePairs': account_pairs(observations, lost),
                         'promotionBySignal': {'repeatDeposits': pairs.label_counts(cases, promoted & repeat),
                                               'newDirectedPair': pairs.label_counts(cases, promoted & new_pair)}}
    ledger = [{'targetTxId': cases[i]['targetTxId'], 'asOf': cases[i]['asOf'], 'baselineRank': rank,
               'ruleMlScore': str(values['ruleMl'][i]), 'ruleScore': observations[i]['rule'], 'ruleFlagged': cases[i]['ruleFlagged'],
               'pairStatus': observations[i]['pairStatus'], 'repeatEvidenceTxIds': [row['txId'] for row in repeat_evidence[i]],
               'selectedBy': [name for name in METHODS if i in picked[name]]} for rank, i in enumerate(order, 1)]
    return results, ledger, changed, cases, observations, repeat_evidence


def verify_changed(data, changed, cases, observations, repeat_evidence):
    originals = pairs.verify_csv(data, cases, observations, ())
    changes = []
    for i in sorted(changed):
        case, observation = cases[i], observations[i]
        row = originals[case['targetTxId']]
        as_of, since = row['timestamp'], case['graph']['windowStart']
        history = data.filter((pl.col(saml.PAIR[0]) == row[saml.PAIR[0]]) & (pl.col(saml.PAIR[1]) == row[saml.PAIR[1]])
                              & pl.col('timestamp').is_between(pl.lit(since), pl.lit(as_of), closed='both')
                              & (pl.col('sourceRow') != row['sourceRow']))
        if row[saml.PAIR[0]] == row[saml.PAIR[1]]:
            status = 'self_transfer'
        elif history.filter(pl.col('timestamp') == as_of).height:
            status = 'same_timestamp_ambiguous'
        else:
            status = 'prior_pair_present' if history.height else 'no_prior_pair_in_window'
        raw_ids = []
        if status != 'self_transfer' and row['Payment_type'] == saml.PAYMENT:
            prior = history.filter((pl.col('timestamp') < as_of) & (pl.col('Payment_type') == saml.PAYMENT))
            count = saml.MINIMUM_COUNT - 1
            if prior.height >= count:
                raw_ids = [saml.transaction_id(number) for number in
                           prior.sort(['timestamp', 'sourceRow'], descending=True).head(count)['sourceRow']]
        if (status != observation['pairStatus'] or raw_ids != [edge['txId'] for edge in repeat_evidence[i]]
                or (row['Laundering_type'] or '') != case['expectedPatternType']):
            raise ValueError('Changed case history did not match the source CSV')
        changes.append({'targetTxId': case['targetTxId'], 'expectedLabel': case['expectedLabel'],
                        'expectedPatternType': case['expectedPatternType'], 'pairStatus': status,
                        'windowStart': since, 'asOf': as_of, 'target': observation['target'],
                        'pairHistoryRowsInWindow': history.height, 'repeatEvidenceTxIds': raw_ids})
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('source-csv', 'cross-dir', 'repeat-dir', 'new-pair-dir', 'development-dir',
                'model-freeze', 'rule-freeze', 'output-dir'):
        parser.add_argument('--' + arg, type=Path, required=True)
    args = parser.parse_args()
    out = args.output_dir
    if out.exists():
        parser.error('Choose a new comparison directory')
    source_sha, model_sha, rule_sha = map(baseline.digest, (args.source_csv, args.model_freeze, args.rule_freeze))
    model = saml.read(args.model_freeze)
    if (model['provenance']['v2FrozenSha256'] != rule_sha
            or any(baseline.digest(saml.ROOT / p) != expected for p, expected in model['provenance']['codeSha256'].items())):
        raise ValueError('Pinned scoring code or rule freeze changed')
    older, hashes, windows, development = load_prior(args, source_sha, model_sha, rule_sha)
    end = datetime.fromisoformat(windows[0][0])
    start = end - timedelta(days=pairs.SAMPLE_DAYS)
    history = start - timedelta(days=pairs.HISTORY_DAYS)
    protocol = {'suite': SUITE, 'sourceSha256': source_sha, 'modelFreezeSha256': model_sha, 'ruleFreezeSha256': rule_sha,
                'priorSampleSha256': hashes, 'priorPeriods': windows, 'start': start.isoformat(),
                'endExclusive': end.isoformat(), 'historyFrom': history.isoformat(), 'graphHops': 2,
                'historyDays': pairs.HISTORY_DAYS, 'samplingSeed': baseline.SEED, 'rankTieSeed': weights.TIE_SEED,
                'reviewBudget': weights.PRIMARY_BUDGET, 'reserve': pairs.RESERVE,
                'sampleSize': {'positive': pairs.POSITIVES, 'normal': pairs.NORMALS}, 'methods': METHODS,
                'selectionPolicy': '28 days immediately before earliest prior test; sample by label and typology before scoring',
                'exclusions': 'prior sample targets and directed pairs, development Cash Deposit directed pairs; retain history',
                'repeatDeposit': {'paymentType': saml.PAYMENT, 'minimumIncludingTarget': saml.MINIMUM_COUNT,
                                  'strictlyEarlier': True},
                'newPair': {'requiresV2Unalerted': True, 'strictlyEarlier': True, 'sameTimestampAmbiguousExcluded': True},
                'rankingPolicy': 'same frozen baseline rank; either-signal union uses at most ten slots total'}
    baseline.save(out / 'protocol.json', protocol)
    raw = saml.source_frame(args.source_csv)
    if raw.select(pl.col('Date').min()).collect(engine='streaming').item() >= history.date().isoformat():
        raise ValueError('Source does not cover the start of the required seven-day history')
    data = saml.date_slice(raw, history, end).collect(engine='streaming')
    index = out / 'saml-index.sqlite3'
    saml.index_slice(data, index, source_sha)
    config = baseline.RuleConfig(**saml.read(args.rule_freeze)['selectedConfig'])
    print(f'Indexed {data.height:,} rows. Freezing new targets before scoring.', flush=True)
    with closing(baseline.SourceIndex(index)) as source:
        select_sample(raw, source, older, development, data, protocol, out)
    packet, sample_sha = pairs.sealed_sample(out / 'sample.json')
    if packet['protocolSha256'] != baseline.digest(out / 'protocol.json'):
        raise ValueError('The scored packet must match the saved protocol')
    with closing(baseline.SourceIndex(index)) as source:
        first = evaluate(source, packet, model, config, protocol)
    with closing(baseline.SourceIndex(index)) as source:
        replay = evaluate(source, packet, model, config, protocol)
    methods, ledger, changed, cases, observations, evidence = first
    if (methods, ledger, changed) != replay[:3]:
        raise ValueError('Replaying the frozen inputs did not reproduce the ranking and selections')
    audited = verify_changed(data, changed, cases, observations, evidence)
    common_scores = [{k: row[k] for k in ('targetTxId', 'asOf', 'baselineRank', 'ruleMlScore', 'ruleFlagged')} for row in ledger]
    scores_sha = saml.seal(common_scores)
    baseline.save(out / 'scores.json', {'sampleSha256': sample_sha, 'commonScoresSha256': scores_sha,
                                        'ledgerSha256': saml.seal(ledger), 'rows': ledger})
    result = {'suite': SUITE, 'sampleSha256': sample_sha, 'commonScoresSha256': scores_sha,
              'sampleSize': len(cases), 'reviewBudget': protocol['reviewBudget'], 'reserveCap': protocol['reserve'],
              'start': protocol['start'], 'endExclusive': protocol['endExclusive'], 'methods': methods,
              'targetCsvChecks': len(cases), 'changedCaseCsvHistoryChecks': len(audited), 'replayExact': True,
              'priorTargetOverlap': packet['priorTargetOverlap'], 'priorDirectedPairOverlap': packet['priorDirectedPairOverlap'],
              'modelCalls': 0, 'changedCases': audited}
    baseline.save(out / 'result.json', result)
    print(json.dumps({key: value for key, value in result.items() if key != 'changedCases'}))


if __name__ == '__main__':
    main()
