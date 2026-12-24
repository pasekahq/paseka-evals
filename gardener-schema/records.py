#!/usr/bin/env python3
"""The paseka-metric v1.1 records (paseka ADR-0180) of a gardener-schema.parse run of one model.

    records.py --out OUT.jsonl --run-id ID --run-at UTC --run-source S --subject-commit SHA --producer-commit SHA
               [--subject-release TAG] [--run-url URL] [--nights NIGHTS.json] [--unit REPORT.json]

--nights is `night.py score --json`: real engine nights, one per rep (`setting.driver`, pack_tokens 8000).
--unit is `score.py --json`: the harness, one unit per call (pack_tokens 0), variant `main`.
The model is the one the calls were answered by; nights or reps of two models are refused.
A night the engine did not end cleanly, or a run over a part of the set, is written as `partial`.
"""
import argparse
import hashlib
import json
import os
import sys

SESSIONS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'sessions.jsonl')
FIELDS = ('kind', 'version', 'metric', 'value', 'unit', 'n', 'dataset', 'slice', 'setting', 'stage', 'subject',
          'models', 'input_snapshot', 'output_snapshot', 'run', 'producer', 'status', 'eval', 'subeval', 'n_total',
          'epochs', 'scorer')
SETTING = {'effort': 'default', 'prompt': 'main', 'max_tokens': 8192, 'variant': 'main'}


def the_one(values, what):
    values = set(values)
    if len(values) != 1:
        raise SystemExit(f'records.py: {what}: {sorted(map(str, values))}, not one')
    return values.pop()


def share(part, whole):
    return round(part / max(1, whole), 6)


def night_rows(nights, total):
    """(model, epochs, setting, status, scorer, producer, figures) of the real nights."""
    model = the_one((n['model'] for n in nights), 'model of the nights')
    n = the_one((x['sessions'] for x in nights), 'sessions of the nights')
    setting = dict(SETTING, route=the_one((x['route'] for x in nights), 'route of the nights'), pack_tokens=8000,
                   driver='paseka-engine night --stage c')
    clean = n == total and all(x['exit'] == 0 for x in nights)
    lost = sum(max(x['units_left'], x['units_failed']) for x in nights)
    candidates, dropped = sum(x['candidates'] for x in nights), sum(x['dropped'] for x in nights)
    return (model, len(nights), setting, 'measured' if clean else 'partial', {'id': 'engine-night-report', 'version': '1'},
            'paseka-evals gardener-schema/night.py', [
                ('gardener.lost_share', share(lost, n * len(nights)), 'share', n, total, {'count': 'sessions'}),
                ('gardener.lost_share', share(dropped, candidates), 'share', candidates, None,
                 {'count': 'dropped_candidates'}),
                ('gardener.accepted_facts', sum(x['accepted'] for x in nights), 'count', n, total, {}),
                ('cost.tokens_in', sum(x['tokens_in'] for x in nights), 'tokens', n, total, {'stage': 'night'}),
                ('cost.tokens_out', sum(x['tokens_out'] for x in nights), 'tokens', n, total, {'stage': 'night'})])


def unit_rows(report, total):
    """The same of the harness's report, prompt `main`, one unit per call, default effort."""
    row = report['pooled']['main/unit/default/main']
    epochs = row['epochs']
    n = row['sessions'] // epochs
    setting = dict(SETTING, route=the_one(row['routes'], 'route of the calls'), pack_tokens=0)
    return (the_one(row['models'], 'model of the calls'), epochs, setting, 'measured' if n == total else 'partial',
            {'id': 'strict-reader', 'version': '2'}, 'paseka-evals gardener-schema/score.py', [
                ('gardener.lost_share', round(row['lost_share'], 6), 'share', n, total, {'count': 'sessions'}),
                ('gardener.lost_share', round(row['lost_valid_share'], 6), 'share', row['a1_valid'], None,
                 {'count': 'candidates'}),
                ('gardener.lost_share', round(row['dropped_share'], 6), 'share', row['produced_final'], None,
                 {'count': 'dropped_candidates'}),
                ('cost.tokens_in', row['tokens_in'], 'tokens', n, total, {'stage': 'night'}),
                ('cost.tokens_out', row['tokens_out'], 'tokens', n, total, {'stage': 'night'})])


def build(args, sessions=SESSIONS):
    with open(sessions, 'rb') as f:
        data = f.read()
    sha, total = hashlib.sha256(data).hexdigest(), len(data.splitlines())
    shapes = []
    if args.nights:
        with open(args.nights, encoding='utf-8') as f:
            shapes.append(night_rows(json.load(f), total))
    if args.unit:
        with open(args.unit, encoding='utf-8') as f:
            shapes.append(unit_rows(json.load(f), total))
    if not shapes:
        raise SystemExit('records.py: give --nights, --unit or both')
    out = []
    for model, epochs, setting, status, scorer, producer, figures in shapes:
        for metric, value, unit, n, n_total, slice_ in figures:
            r = {'kind': 'paseka-metric', 'version': 1.1, 'metric': metric, 'value': value, 'unit': unit, 'n': n,
                 'dataset': {'id': 'gardener-schema-sessions', 'sha256': sha, 'subset': None, 'origin': 'synthetic'},
                 'slice': slice_, 'setting': setting, 'stage': 'night',
                 'subject': {'release': args.subject_release, 'commit': args.subject_commit}, 'models': {'night': model},
                 'input_snapshot': f'gardener-schema-sessions-{sha[:12]}', 'output_snapshot': None,
                 'run': {'id': args.run_id, 'at': args.run_at, 'class': 'model-stage', 'source': args.run_source,
                         'url': args.run_url},
                 'producer': {'name': producer, 'commit': args.producer_commit}, 'status': status,
                 'eval': 'gardener-schema', 'subeval': 'gardener-schema.parse', 'n_total': n_total, 'epochs': epochs,
                 'scorer': scorer}
            out.append({k: r[k] for k in FIELDS})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    for name in ('out', 'run-id', 'run-at', 'run-source', 'subject-commit', 'producer-commit'):
        ap.add_argument('--' + name, required=True)
    for name in ('subject-release', 'run-url', 'nights', 'unit'):
        ap.add_argument('--' + name)
    args = ap.parse_args(argv)
    records = build(args)
    with open(args.out, 'w', encoding='utf-8') as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    print(f'{len(records)} records -> {args.out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
