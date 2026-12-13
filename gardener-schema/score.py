"""Score the raw answers of run.py under every variant of the card and print one table.

    python3 -I score.py RAW.jsonl [RAW.jsonl ...] [--json OUT.json]

A variant is a reader (strict as main, or with the issue's fixes) plus a retry policy, applied to
the same recorded calls of one (effort, rep, system) run:
- main:        strict reader; a rejected first answer is asked again with the same prompt (A2same).
- drop:        a bad candidate is dropped alone; an unreadable answer is asked again (A2same).
- ttl_none:    an unknown ttl_kind reads as None; otherwise strict; retry A2same.
- retry_err:   strict reader; a rejected first answer is asked again with the error (A2err).
- all:         drop + ttl_none, retry A2err for an unreadable answer.
Only one night is modelled (main asks twice a night; a session left is tried again on the next
nights, up to 3, which the eval does not replay).

Prices: the night's own prices of the install's config (night.price_input 1.0, price_output 5.0
USD per million tokens; no caching in stage c). The calls ran on the subscription, no money spent.
"""
import json
import math
import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parse  # noqa: E402

PRICE_IN, PRICE_OUT = 1.0, 5.0
VARIANTS = {
    # name: (drop_bad, ttl_none, retry call)
    'main': (False, False, 'A2same'),
    'drop': (True, False, 'A2same'),
    'ttl_none': (False, True, 'A2same'),
    'retry_err': (False, False, 'A2err'),
    'drop+ttl_none': (True, True, 'A2same'),
    'all': (True, True, 'A2err'),
    # Extra, not in the issue: an out-of-range message n is moved to the one transcript message
    # whose text first holds the marker [n] (a pasted chat line), else the candidate is dropped.
    'all+remap': (True, True, 'A2err'),
}
SESSIONS = {}


def remap(dropped, raw_candidates, session):
    """Candidates of `dropped` that only named a pasted line's number, moved to its message."""
    out = []
    for i, e in dropped:
        if e.why != 'candidate names a message not in the transcript':
            continue
        n = raw_candidates[i]['message']
        hits = [k for k, m in enumerate(session['messages'], 1) if f'[{n}]' in m['text']]
        if hits:  # the first message that holds the line quotes it; later ones cite it
            out.append(i)
    return out



def read(reply, count, drop_bad, ttl_none, session=None):
    """(kept, dropped, produced, remapped) or None when the reader rejects the whole answer."""
    if reply is None or reply.get('error') or reply.get('stop') in ('max_tokens', 'refusal'):
        return None
    try:
        _, kept, dropped, produced = parse.parse_history(reply['text'], count, drop_bad, ttl_none)
    except parse.Malformed:
        return None
    moved = []
    if session is not None and dropped:
        moved = remap(dropped, parse.obj(reply['text'])['candidates'], session)
        dropped = [d for d in dropped if d[0] not in moved]
    return kept, dropped, produced, len(moved)


def usage(reply):
    u = (reply or {}).get('usage') or {}
    return u.get('input', 0) + u.get('cache_read', 0) + u.get('cache_write', 0), u.get('output', 0)


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def score(records, variant):
    drop_bad, ttl_none, retry = VARIANTS[variant]
    s = Counter()
    if variant.endswith('+remap') and not SESSIONS:
        raise SystemExit('variant all+remap needs --sessions')
    for r in records:
        count = r['messages']
        a1 = r['calls']['A1']
        s['sessions'] += 1
        ti, to = usage(a1)
        s['calls'] += 1
        audit = parse.audit(a1['text'], count) if not a1.get('error') else None
        valid_a1 = (audit[0] - len(audit[1])) if audit else 0
        s['a1_valid'] += valid_a1
        sess = SESSIONS.get(r['id']) if variant.endswith('+remap') else None
        got = read(a1, count, drop_bad, ttl_none, sess)
        if got is None:
            again = r['calls'].get(retry)
            if again is None:
                raise SystemExit(f"{r['id']}: no {retry} call recorded for a rejected answer")
            s['retried'] += 1
            s['calls'] += 1
            i2, o2 = usage(again)
            ti, to = ti + i2, to + o2
            got = read(again, count, drop_bad, ttl_none, sess)
        s['tokens_in'] += ti
        s['tokens_out'] += to
        if got is None:
            s['lost_sessions'] += 1
            s['empty_sessions'] += 1
            s['lost_valid'] += valid_a1
            continue
        kept, dropped, produced, moved = got
        s['remapped'] += moved
        s['delivered'] += len(kept) + moved
        s['dropped'] += len(dropped)
        s['produced_final'] += produced
        s['ttl_to_none'] += sum(1 for c in kept if c['ttl_raw'] and c['ttl_kind'] is None)
        if not kept:
            s['empty_sessions'] += 1
    s['usd'] = (s['tokens_in'] * PRICE_IN + s['tokens_out'] * PRICE_OUT) / 1e6
    return s


def model_stats(records):
    """What the model wrote in its first answers, independent of the variant."""
    m = Counter()
    whys = Counter()
    ttl_values = Counter()
    off_prompt = Counter()
    sessions_bad = Counter()
    for r in records:
        a1 = r['calls']['A1']
        m['answers'] += 1
        if a1.get('error'):
            m['gateway_error'] += 1
            continue
        m['thinking'] += 1 if a1.get('thinking_blocks') else 0
        if a1.get('stop') == 'max_tokens':
            m['max_tokens'] += 1
        audit = parse.audit(a1['text'], r['messages'])
        if audit is None:
            m['unreadable'] += 1
            continue
        produced, bad, off = audit
        m['produced'] += produced
        m['bad'] += len(bad)
        kinds = set()
        for _, why, detail in bad:
            whys[why] += 1
            kinds.add(why)
            if why == 'candidate ttl_kind is unknown':
                ttl_values[detail.split('=', 1)[1]] += 1
        for w in kinds:
            sessions_bad[w] += 1
        if bad:
            m['sessions_with_bad'] += 1
        for v in off:
            off_prompt[v] += 1
    return m, whys, ttl_values, off_prompt, sessions_bad


def main():
    argv = sys.argv[1:]
    out_json = sessions = None
    if '--json' in argv:
        out_json = argv.pop(argv.index('--json') + 1)
        argv.remove('--json')
    if '--sessions' in argv:
        sessions = argv.pop(argv.index('--sessions') + 1)
        argv.remove('--sessions')
        with open(sessions, encoding='utf-8') as f:
            for line in f:
                r = json.loads(line)
                SESSIONS[r['id']] = r
    paths = argv
    runs = defaultdict(list)
    for p in paths:
        with open(p, encoding='utf-8') as f:
            for line in f:
                r = json.loads(line)
                runs[(r['system'], r['effort'], r['rep'])].append(r)
    report = {'runs': {}, 'pooled': {}}
    print('## Model behaviour of the first answers (A1), per run\n')
    print('| run | sessions | thinking | candidates | out of schema | sessions hit | bad message | unknown ttl_kind | other | ttl values outside the prompt\'s 12 (enum) |')
    print('|---|---|---|---|---|---|---|---|---|---|')
    pooled_models = defaultdict(list)
    for key in sorted(runs):
        recs = runs[key]
        m, whys, ttl_values, off, sb = model_stats(recs)
        pooled_models[key[:2]].extend(recs)
        other = m['bad'] - whys['candidate names a message not in the transcript'] - whys['candidate ttl_kind is unknown']
        print(f"| {'/'.join(map(str, key))} | {m['answers']} | {m['thinking']} | {m['produced']} | "
              f"{m['bad']} ({m['bad'] / max(1, m['produced']):.2%}) | {m['sessions_with_bad']} "
              f"({m['sessions_with_bad'] / max(1, m['answers']):.1%}) | "
              f"{whys['candidate names a message not in the transcript']} | {whys['candidate ttl_kind is unknown']} | "
              f"{other} | {dict(off)} |")
        report['runs']['/'.join(map(str, key))] = {
            'model': dict(m), 'whys': dict(whys), 'ttl_values': dict(ttl_values), 'off_prompt': dict(off),
            'sessions_by_why': dict(sb),
            'variants': {v: dict(score(recs, v)) for v in VARIANTS if SESSIONS or not v.endswith('+remap')}}
    print('\nUnknown ttl_kind values written (all runs):',
          dict(sum((Counter(report['runs'][k]['ttl_values']) for k in report['runs']), Counter()).most_common()))
    print('\n## Variants, pooled over reps (one night: first call and at most one retry)\n')
    print('| prompt/effort | variant | sessions | without facts (95% CI) | lost whole | lost valid candidates | dropped bad | ttl to None | delivered / produced | retries | tokens in | tokens out | USD at night prices | USD / 100 sessions |')
    print('|---|---|---|---|---|---|---|---|---|---|---|---|---|---|')
    for key in sorted(pooled_models):
        recs = pooled_models[key]
        for v in VARIANTS:
            if v.endswith('+remap') and not SESSIONS:
                continue
            s = score(recs, v)
            n = s['sessions']
            lo, hi = wilson(s['empty_sessions'], n)
            row = {
                'sessions': n, 'empty_sessions': s['empty_sessions'], 'empty_share': s['empty_sessions'] / n,
                'empty_ci': [lo, hi], 'lost_sessions': s['lost_sessions'],
                'lost_valid_share': s['lost_valid'] / max(1, s['a1_valid']),
                'dropped_share': s['dropped'] / max(1, s['produced_final']),
                'valid_share': s['delivered'] / max(1, s['produced_final'] + 0),
                'delivered': s['delivered'], 'remapped': s['remapped'], 'ttl_to_none': s['ttl_to_none'], 'retries': s['retried'],
                'tokens_in': s['tokens_in'], 'tokens_out': s['tokens_out'], 'usd': s['usd']}
            report['pooled'][f"{key[0]}/{key[1]}/{v}"] = row
            print(f"| {key[0]}/{key[1]} | {v} | {n} | {s['empty_sessions']} ({row['empty_share']:.1%}, {lo:.1%}–{hi:.1%}) | "
                  f"{s['lost_sessions']} | {s['lost_valid']} ({row['lost_valid_share']:.1%}) | {s['dropped']} ({row['dropped_share']:.2%}) | "
                  f"{s['ttl_to_none']} | {s['delivered']} / {s['produced_final']} ({row['valid_share']:.1%}) | {s['retried']} | "
                  f"{s['tokens_in']} | {s['tokens_out']} | {s['usd']:.3f} | {100 * s['usd'] / n:.3f} |")
    if out_json:
        with open(out_json, 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False, indent=1)


if __name__ == '__main__':
    main()
