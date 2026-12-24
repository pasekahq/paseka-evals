#!/usr/bin/env python3
"""Stage c of the real night gardener over the synthetic sessions, on a throwaway stack.

    night.py run --bin DIR --work DIR [--sessions FILE] [--route small] [--every N] [--concurrency N]
                 [--system FILE]
    night.py score WORK [WORK ...] [--json OUT.json]

`run.py` renders the engine's prompt in Python; this runs `paseka-engine night --stage c` itself, so
packing, splitting, the retry and the reader are the engine's own. WORK gets its own archive, garden,
night state and sockets (memorybench/pstack.py), no live service is touched. Every session of the
set is one unit: a session key the set holds twice gets its id appended. The calls go to the qb
gateway of PSTACK_GATEWAY on `--route` through a recording C4G proxy (WORK/cassette.jsonl).

The engine ends its night when the gateway fails (overloaded, unavailable, a cut stream) and the
next night goes on from the queue. `run` does that at once: it repeats the night while the report's
`total` names an error of the gateway, at most MAX_RESUMES times, and records each run. A unit the
model's answer lost is not such an error: the night ends without it, as it does for an owner.

`--system` puts the text of FILE in place of the engine's stage c prompt on the way to the gateway, to
try a prompt before a build has it.

`score` prints one JSON object per WORK. The model is the one the vendor names in its answers
(`stop.model`), never the route's name: a cassette of more than one model is refused.
"""
import argparse
import collections
import glob
import json
import os
import sqlite3
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SESSIONS = os.path.join(HERE, 'data', 'sessions.jsonl')
TAG = 'synth'
MAX_RESUMES = 200
RESUME_WAIT_S = 20
SCREENED = ('foreign', 'moment', 'minor', 'outsider', 'assistant', 'code')


def pick(sessions, every=1):
    """Every `every`-th session, a repeated (source, session) key made unique by its id."""
    keys = collections.Counter((r['source'], r['session']) for r in sessions)
    out = []
    for r in sessions[::every]:
        if keys[(r['source'], r['session'])] > 1:
            r = dict(r, session=f"{r['session']}~{r['id']}")
        out.append(r)
    return out


def last_total(rd):
    """The `total` line of the newest night report under the container directory `rd`, or {}."""
    reports = sorted(glob.glob(os.path.join(rd, 'night', 'runs', '*.jsonl')))
    if not reports:
        return {}
    with open(reports[-1], encoding='utf-8') as f:
        totals = [d for d in map(json.loads, filter(str.strip, f)) if d.get('type') == 'total']
    return totals[-1] if totals else {}


def gateway_error(total):
    """The error of a night the gateway ended, else None."""
    error = total.get('error') or ''
    return error if 'gateway' in error or 'overloaded' in error or 'unavailable' in error else None


def run(args):
    work = os.path.abspath(args.work)
    if os.path.exists(os.path.join(work, 'cassette.jsonl')):
        raise SystemExit(f'{work}: holds a run already')
    os.makedirs(work, exist_ok=True)
    os.environ['PSTACK_ROOT'] = work
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'memorybench'))
    import pstack
    pstack.BIN = os.path.abspath(args.bin)
    with open(args.sessions, encoding='utf-8') as f:
        picked = pick([json.loads(x) for x in f], args.every)
    items = os.path.join(work, 'items.in.jsonl')
    with open(items, 'w', encoding='utf-8') as f:
        for r in picked:
            for i, m in enumerate(r['messages'], 1):
                f.write(json.dumps({'source': r['source'], 'external_id': f"{r['session']}/{i}", 'who': m['who'],
                                    'at': m['at'], 'text': m['text']}, ensure_ascii=False) + '\n')
    with open(os.path.join(work, 'picked.json'), 'w', encoding='utf-8') as f:
        json.dump([{k: r[k] for k in ('id', 'source', 'session', 'shape')} for r in picked], f, ensure_ascii=False)
    config = pstack.config

    def without_embedder(tag, roles, route=pstack.ROUTE, sources=pstack.SOURCE):
        # stage c does not need the dense side
        text = config(tag, roles, route, sources)
        return text[:text.index('[garden.embedder]')] + text[text.index('[night]'):]

    pstack.config = without_embedder
    d, proxy, runs = pstack.cdir(TAG), None, []
    engine = os.path.join(pstack.BIN, 'paseka-engine')
    env = dict(pstack.paseka_env(engine), PASEKA_NIGHT_CONCURRENCY=str(args.concurrency))
    try:
        pstack.up(TAG, None, route=args.route, sources=','.join(sorted({r['source'] for r in picked})))
        pstack.put(TAG, items)
        logs = os.path.join(d, 'logs')
        proxy = pstack.C4GProxy('record', os.path.join(work, 'cassette.jsonl'), pstack.proxy_socket(TAG),
                                os.path.join(logs, 'unrecorded.jsonl'), os.path.join(logs, 'c4g-proxy.log'),
                                pstack.GATEWAY, system=args.system)
        night_cfg = os.path.join(d, 'paseka.night.toml')
        with open(night_cfg, 'w', encoding='utf-8') as f:
            f.write(pstack.proxied_config(os.path.join(d, 'paseka.toml'), proxy.sock))
        while True:
            t0 = time.time()
            p = subprocess.run([engine, 'night', '--config', night_cfg,
                                '--stage', 'c'], capture_output=True, text=True, env=env)
            error = gateway_error(last_total(d))
            runs.append({'exit': p.returncode, 'seconds': round(time.time() - t0, 1), 'gateway_error': error,
                         'stderr': p.stderr[-1500:]})
            with open(os.path.join(work, 'runs.json'), 'w', encoding='utf-8') as f:
                json.dump({'route': args.route, 'every': args.every, 'concurrency': args.concurrency, 'runs': runs},
                          f, ensure_ascii=False, indent=1)
            print(f"night run {len(runs)}: exit {p.returncode}, {runs[-1]['seconds']} s, gateway error {error}",
                  file=sys.stderr, flush=True)
            if error is None or len(runs) > MAX_RESUMES:
                break
            time.sleep(RESUME_WAIT_S)
    finally:
        if proxy is not None:
            proxy.stop()
        pstack.down(TAG)
    return runs[-1]['exit']


def answers(cassette):
    """(vendor's model, stop reason, usage) of every recorded turn that stopped."""
    out = []
    with open(cassette, encoding='utf-8') as f:
        for line in f:
            events = json.loads(line)['answer'].get('events', [])
            stop = next((e for e in events if e.get('type') == 'stop'), None)
            usage = [e['usage'] for e in events if e.get('type') == 'usage']
            if stop:
                out.append((stop.get('model'), stop.get('reason'), usage[-1] if usage else {}))
    return out


def model_of(turns, where):
    """The one model the vendor named in `turns`."""
    models = {m for m, _, _ in turns}
    if len(models) != 1 or None in models:
        raise SystemExit(f'{where}: answered by {sorted(map(str, models))}, not by one named model')
    return models.pop()


def score(work):
    rd = os.path.join(work, 'containers', TAG)
    lines = []
    for report in sorted(glob.glob(os.path.join(rd, 'night', 'runs', '*.jsonl'))):
        with open(report, encoding='utf-8') as f:
            lines += [json.loads(x) for x in f if x.strip()]
    calls = [x for x in lines if x.get('type') == 'session']
    totals = [x for x in lines if x.get('type') == 'total']
    with open(os.path.join(rd, 'night', 'queue-units.tsv'), encoding='utf-8') as f:
        left = sum(1 for _ in f) - 1
    turns = answers(os.path.join(work, 'cassette.jsonl'))
    model = model_of(turns, work)
    with open(os.path.join(work, 'picked.json'), encoding='utf-8') as f:
        picked = json.load(f)
    with open(os.path.join(work, 'runs.json'), encoding='utf-8') as f:
        meta = json.load(f)
    c = collections.Counter()
    for x in calls:
        if x['outcome'] not in ('done', 'split'):
            c['units_failed'] += x.get('units', 1)
        c['candidates'] += x.get('candidates', 0)
        c['split'] += x['outcome'] == 'split'
        for drop in x.get('dropped', []):
            c['dropped'] += 1
            c['dropped_' + str(drop.get('key'))] += 1
    item_of = {}
    with open(os.path.join(rd, 'items.jsonl'), encoding='utf-8') as f:
        for x in f:
            it = json.loads(x)
            item_of['archive:' + it['id']] = it['external_id'].rsplit('/', 1)[0]
    db = sqlite3.connect(f"file:{os.path.join(rd, 'garden.sqlite3')}?mode=ro", uri=True)
    try:
        with_facts = {item_of[s] for (s,) in db.execute('SELECT DISTINCT source_ref FROM fact_sources') if s in item_of}
        (facts,) = db.execute('SELECT count(*) FROM facts').fetchone()
    finally:
        db.close()
    outs = sorted(u.get('output', 0) for _, _, u in turns)
    n = len(picked)
    return {
        'work': os.path.basename(os.path.normpath(work)), 'model': model, 'route': meta['route'], 'sessions': n,
        'night_runs': len(meta['runs']), 'gateway_failures': sum(1 for r in meta['runs'] if r['gateway_error']),
        'exit': meta['runs'][-1]['exit'], 'seconds': round(sum(r['seconds'] for r in meta['runs'])),
        'units_left': left, 'units_failed': c['units_failed'], 'split': c['split'],
        'sessions_without_facts': sum(1 for p in picked if p['session'] not in with_facts),
        'candidates': c['candidates'], 'dropped': c['dropped'],
        'dropped_by_key': {k[8:]: v for k, v in sorted(c.items()) if k.startswith('dropped_')},
        'proposed': sum(t.get('proposed', 0) for t in totals), 'accepted': sum(t.get('accepted', 0) for t in totals),
        'refused': sum(t.get('refused', 0) for t in totals), 'digest': sum(t.get('digest', 0) for t in totals),
        'screened': {k: sum(t.get('screened_' + k, 0) for t in totals) for k in SCREENED},
        'facts_in_garden': facts, 'turns': len(turns), 'stops': dict(collections.Counter(r for _, r, _ in turns)),
        'tokens_in': sum(u.get('input', 0) + u.get('cache_read', 0) + u.get('cache_write', 0) for _, _, u in turns),
        'tokens_out': sum(outs), 'out_mean': round(sum(outs) / max(1, len(outs))),
        'out_p95': outs[int(0.95 * (len(outs) - 1))] if outs else 0, 'out_max': outs[-1] if outs else 0,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run')
    r.add_argument('--bin', required=True)
    r.add_argument('--work', required=True)
    r.add_argument('--sessions', default=SESSIONS)
    r.add_argument('--route', default='small')
    r.add_argument('--every', type=int, default=1, help='take every N-th session of the set')
    r.add_argument('--concurrency', type=int, default=4, help='calls in flight; 4 is the default of the engine')
    r.add_argument('--system', help='a file whose text replaces the stage c prompt of the engine')
    s = sub.add_parser('score')
    s.add_argument('work', nargs='+')
    s.add_argument('--json')
    args = ap.parse_args()
    if args.cmd == 'run':
        return run(args)
    rows = [score(w) for w in args.work]
    if args.json:
        with open(args.json, 'w', encoding='utf-8') as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)
    for row in rows:
        print(json.dumps(row, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
