#!/usr/bin/env python3
"""The paseka-metric v1.1 records (paseka ADR-0180) of a gardener-trivia.choice run of one prompt.

    records.py --table TABLE.json --sessions FILE --subset dev|held --prompt NAME --model ID --out OUT.jsonl
               --run-id ID --run-at UTC --run-source S --subject-commit SHA --producer-commit SHA

TABLE is `score.py table --json` of the nights of one arm at one floor; the figures are pooled over them.
"""
import argparse
import hashlib
import json


def build(args, rows, data):
    if len({r['least'] for r in rows}) != 1:
        raise SystemExit('records.py: nights of two floors')
    sha = hashlib.sha256(data).hexdigest()
    kept, important = sum(r['kept'] for r in rows), rows[0]['important']
    figures = [('gardener.trivial_share', sum(r['trivial'] for r in rows) / max(1, kept), kept, None),
               ('gardener.lost_share', sum(r['lost'] for r in rows) / (important * len(rows)), important, important)]
    return [{'kind': 'paseka-metric', 'version': 1.1, 'metric': metric, 'value': round(value, 6), 'unit': 'share', 'n': n,
             'dataset': {'id': 'gardener-trivia-chats', 'sha256': sha, 'subset': args.subset, 'origin': 'synthetic'},
             'slice': {}, 'setting': {'prompt': args.prompt, 'least': rows[0]['least'], 'route': 'small',
                                      'driver': 'paseka-engine night --stage c'},
             'stage': 'night', 'subject': {'release': None, 'commit': args.subject_commit}, 'models': {'night': args.model},
             'input_snapshot': f'gardener-trivia-chats-{sha[:12]}', 'output_snapshot': None,
             'run': {'id': args.run_id, 'at': args.run_at, 'class': 'model-stage', 'source': args.run_source, 'url': None},
             'producer': {'name': 'paseka-evals gardener-trivia/score.py', 'commit': args.producer_commit},
             'status': 'measured', 'eval': 'gardener-trivia', 'subeval': 'gardener-trivia.choice', 'n_total': n_total,
             'epochs': len(rows), 'scorer': {'id': 'item-judge', 'version': '1'}} for metric, value, n, n_total in figures]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    for name in ('table', 'sessions', 'subset', 'prompt', 'model', 'out', 'run-id', 'run-at', 'run-source',
                 'subject-commit', 'producer-commit'):
        ap.add_argument('--' + name, required=True)
    args = ap.parse_args(argv)
    with open(args.table, encoding='utf-8') as f, open(args.sessions, 'rb') as s:
        records = build(args, json.load(f), s.read())
    with open(args.out, 'a', encoding='utf-8') as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + '\n' for r in records)


if __name__ == '__main__':
    main()
