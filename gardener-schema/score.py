"""Score the raw answers of run.py under every variant and print the tables.

    python3 -I score.py RAW.jsonl [RAW.jsonl ...] [--sessions SESSIONS.jsonl] [--json OUT.json]

A variant is a reader plus a retry policy, applied to the same recorded calls of one
(system, shape, effort, rep) run:
- main:             the reader of paseka 7cd8fffc (a bad candidate dropped alone, an unknown
                    ttl_kind as none, a date that is no full date absent, pre-1970 kept); a
                    malformed first answer is asked again with the error (A2err), one that hit
                    max_tokens or was refused with the same prompt (A2same). The engine as it is.
- retry_same:       the reader of main; every rejected first answer asked again with the same prompt.
- strict:           the reader of d8aa01e3 (any bad candidate rejects the whole answer; unknown
                    ttl_kind and a bad or pre-1970 date break the candidate), retry A2same: the
                    2026-12-13 engine's rules on today's prompt.
- strict+retry_err: the d8aa01e3 reader, retry with the error (A2err).
- main+remap:       main, and a `message` outside the transcript moved to the first line whose
                    text holds `[n]` (a pasted chat line); eval only.
Only one night is modelled (a unit left is tried again on a later night, not replayed here).
A call of a pack holds several sessions: a call left loses each of them.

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
ENGINE = {}
STRICT = {'strict': True, 'ttl_strict': True, 'date_strict': True}
VARIANTS = {
    # name: (reader rules, retry policy, remap)
    'main': (ENGINE, 'engine', False),
    'retry_same': (ENGINE, 'A2same', False),
    'strict': (STRICT, 'A2same', False),
    'strict+retry_err': (STRICT, 'A2err', False),
    'main+remap': (ENGINE, 'engine', True),
}
SESSIONS = {}
OUT_OF_RANGE = 'candidate names a message not in the transcript'


def lines_of(rec):
    """The texts of the transcript lines of a record's call, in order (for remap)."""
    out = []
    for sid in rec['ids']:
        out.extend(m['text'] for m in SESSIONS[sid]['messages'])
    return out


def read(reply, count, rules, lines=None):
    """(kept, dropped, produced) or None when the reader rejects the whole answer. With `lines`,
    an out-of-range message that a line quotes as `[n]` is moved to that line."""
    if reply is None or reply.get('error') or reply.get('stop') in ('max_tokens', 'refusal'):
        return None
    try:
        _, kept, dropped, produced = parse.parse_history(reply['text'], count, **rules)
    except parse.Malformed:
        return None
    if lines is not None and dropped:
        raw = parse.obj(reply['text'])['candidates']
        still = []
        for i, e in dropped:
            n = raw[i].get('message')
            hits = [k for k, t in enumerate(lines, 1) if e.why == OUT_OF_RANGE and f'[{n}]' in t]
            if hits:
                fixed = dict(raw[i], message=hits[0])
                try:
                    c = parse.candidate(fixed, count, **{k: v for k, v in rules.items() if k != 'strict'})
                    c['remapped'] = True
                    kept.append(c)
                    continue
                except parse.Malformed:
                    pass
            still.append((i, e))
        dropped = still
    return kept, dropped, produced


def retry_of(rec, a1, policy, rules):
    if policy != 'engine':
        return policy
    if a1.get('stop') in ('max_tokens', 'refusal'):
        return 'A2same'
    return 'A2err'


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


def unit_of(ends, message):
    for k, end in enumerate(ends):
        if message <= end:
            return k
    return len(ends) - 1


def score(records, variant):
    rules, policy, remap = VARIANTS[variant]
    s = Counter()
    if remap and not SESSIONS:
        raise SystemExit('variant main+remap needs --sessions')
    for r in records:
        count, ids, ends = r['messages'], r['ids'], r['ends']
        a1 = r['calls']['A1']
        s['calls_first'] += 1
        s['sessions'] += len(ids)
        ti, to = usage(a1)
        s['calls'] += 1
        audit = parse.audit(a1['text'], count) if not a1.get('error') else None
        valid_a1 = (audit[0] - len(audit[1])) if audit else 0
        s['a1_valid'] += valid_a1
        lines = lines_of(r) if remap else None
        got = read(a1, count, rules, lines)
        if got is None:
            retry = retry_of(r, a1, policy, rules)
            again = r['calls'].get(retry)
            if again is None:
                raise SystemExit(f"{r['id']}: no {retry} call recorded for a rejected answer")
            s['retried'] += 1
            s['calls'] += 1
            i2, o2 = usage(again)
            ti, to = ti + i2, to + o2
            got = read(again, count, rules, lines)
        s['tokens_in'] += ti
        s['tokens_out'] += to
        if got is None:
            s['lost_calls'] += 1
            s['lost_sessions'] += len(ids)
            s['empty_sessions'] += len(ids)
            s['lost_valid'] += valid_a1
            continue
        kept, dropped, produced = got
        s['delivered'] += len(kept)
        s['remapped'] += sum(1 for c in kept if c.get('remapped'))
        s['dropped'] += len(dropped)
        s['produced_final'] += produced
        s['ttl_to_none'] += sum(1 for c in kept if c['ttl_raw'] and c['ttl_kind'] is None)
        s['date_gone'] += sum(1 for c in kept if c['date_gone'])
        s['pre_1970'] += sum(1 for c in kept if c['pre_1970'])
        per = [0] * len(ids)
        for c in kept:
            why = parse.screen(c)
            s['screen_' + (why or 'proposed')] += 1
            if why is None:
                per[unit_of(ends, c['message'])] += 1
        s['proposed'] += sum(per)
        s['empty_sessions'] += sum(1 for k in range(len(ids))
                                   if not any(unit_of(ends, c['message']) == k for c in kept))
        s['no_proposal_sessions'] += sum(1 for p in per if p == 0)
    s['usd'] = (s['tokens_in'] * PRICE_IN + s['tokens_out'] * PRICE_OUT) / 1e6
    return s


def model_stats(records):
    """What the model wrote in its first answers, independent of the variant."""
    m = Counter()
    whys = Counter()
    ttl_values = Counter()
    off_prompt = Counter()
    calls_bad = Counter()
    about = Counter()
    for r in records:
        a1 = r['calls']['A1']
        m['answers'] += 1
        if a1.get('error'):
            m['gateway_error'] += 1
            continue
        m['thinking'] += 1 if a1.get('thinking_blocks') else 0
        if a1.get('stop') == 'max_tokens':
            m['max_tokens'] += 1
        if a1.get('stop') == 'refusal':
            m['refusal'] += 1
        if read(a1, r['messages'], ENGINE) is None:
            m['engine_rejects'] += 1  # the engine asks a second time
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
            calls_bad[w] += 1
        if bad:
            m['calls_with_bad'] += 1
        for v in off:
            off_prompt[v] += 1
        for c in parse.obj(a1['text'])['candidates']:
            if isinstance(c, dict):
                about[str(c.get('about'))] += 1
    return m, whys, ttl_values, off_prompt, calls_bad, about


def main():
    argv = sys.argv[1:]
    out_json = None
    if '--json' in argv:
        out_json = argv.pop(argv.index('--json') + 1)
        argv.remove('--json')
    if '--sessions' in argv:
        path = argv.pop(argv.index('--sessions') + 1)
        argv.remove('--sessions')
        with open(path, encoding='utf-8') as f:
            for line in f:
                r = json.loads(line)
                SESSIONS[r['id']] = r
    runs = defaultdict(list)
    for p in argv:
        with open(p, encoding='utf-8') as f:
            for line in f:
                r = json.loads(line)
                r.setdefault('ids', [r['id']])
                r.setdefault('ends', [r['messages']])
                r.setdefault('shape', 'unit')
                runs[(r['system'], r['shape'], r['effort'], r['rep'])].append(r)
    report = {'runs': {}, 'pooled': {}}
    print('## Model behaviour of the first answers (A1), per run\n')
    print('Out of schema: judged by the d8aa01e3 rules, candidate by candidate (`parse.audit`); '
          'the reader of 7cd8fffc drops such a candidate alone, or reads an unknown ttl_kind as '
          'none and a bad date as absent.\n')
    print('| run | calls | sessions | thinking | max_tokens | candidates | out of schema | calls hit | '
          'bad message | unknown ttl_kind | bad date | other | rejected whole by 7cd8fffc | about |')
    print('|---|---|---|---|---|---|---|---|---|---|---|---|---|---|')
    pooled = defaultdict(list)
    for key in sorted(runs):
        recs = runs[key]
        m, whys, ttl_values, off, cb, about = model_stats(recs)
        pooled[key[:3]].extend(recs)
        known = (whys[OUT_OF_RANGE] + whys['candidate ttl_kind is unknown']
                 + whys['candidate date is not YYYY-MM-DD'])
        print(f"| {'/'.join(map(str, key))} | {m['answers']} | {sum(len(r['ids']) for r in recs)} | "
              f"{m['thinking']} | {m['max_tokens']} | {m['produced']} | "
              f"{m['bad']} ({m['bad'] / max(1, m['produced']):.2%}) | {m['calls_with_bad']} "
              f"({m['calls_with_bad'] / max(1, m['answers']):.1%}) | {whys[OUT_OF_RANGE]} | "
              f"{whys['candidate ttl_kind is unknown']} | {whys['candidate date is not YYYY-MM-DD']} | "
              f"{m['bad'] - known} | {m['engine_rejects']} | "
              f"{dict(about.most_common())} |")
        report['runs']['/'.join(map(str, key))] = {
            'model': dict(m), 'whys': dict(whys), 'ttl_values': dict(ttl_values), 'off_prompt': dict(off),
            'calls_by_why': dict(cb), 'about': dict(about),
            'variants': {v: dict(score(recs, v)) for v in VARIANTS if SESSIONS or not VARIANTS[v][2]}}
    print('\nOut-of-schema causes (all runs):',
          dict(sum((Counter(report['runs'][k]['whys']) for k in report['runs']), Counter()).most_common()))
    print('Unknown ttl_kind values written (all runs):',
          dict(sum((Counter(report['runs'][k]['ttl_values']) for k in report['runs']), Counter()).most_common()))
    print('\n## Variants, pooled over reps (one night: first call and at most one retry)\n')
    print('| prompt/shape/effort | variant | sessions | lost (95% CI) | without facts | lost valid candidates | '
          'dropped bad | ttl to none | date absent | delivered / produced | proposed after screen | '
          'retries | tokens in | tokens out | USD at night prices | USD / 100 sessions |')
    print('|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|')
    for key in sorted(pooled):
        recs = pooled[key]
        for v in VARIANTS:
            if VARIANTS[v][2] and not SESSIONS:
                continue
            s = score(recs, v)
            n = s['sessions']
            lo, hi = wilson(s['lost_sessions'], n)
            row = {
                'sessions': n, 'calls': s['calls_first'], 'lost_sessions': s['lost_sessions'],
                'lost_share': s['lost_sessions'] / n, 'lost_ci': [lo, hi], 'lost_calls': s['lost_calls'],
                'empty_sessions': s['empty_sessions'], 'no_proposal_sessions': s['no_proposal_sessions'],
                'a1_valid': s['a1_valid'], 'lost_valid': s['lost_valid'],
                'lost_valid_share': s['lost_valid'] / max(1, s['a1_valid']),
                'dropped': s['dropped'], 'produced_final': s['produced_final'],
                'dropped_share': s['dropped'] / max(1, s['produced_final']),
                'delivered': s['delivered'], 'remapped': s['remapped'], 'ttl_to_none': s['ttl_to_none'],
                'date_gone': s['date_gone'], 'pre_1970': s['pre_1970'], 'proposed': s['proposed'],
                'screen': {k[7:]: v2 for k, v2 in s.items() if k.startswith('screen_')},
                'retries': s['retried'], 'tokens_in': s['tokens_in'], 'tokens_out': s['tokens_out'],
                'usd': s['usd'], 'epochs': len({r['rep'] for r in recs}),
                'models': sorted({str(r['calls']['A1'].get('model')) for r in recs}),
                'routes': sorted({r.get('route', 'small') for r in recs})}
            report['pooled'][f"{key[0]}/{key[1]}/{key[2]}/{v}"] = row
            print(f"| {'/'.join(key)} | {v} | {n} | {s['lost_sessions']} ({row['lost_share']:.1%}, "
                  f"{lo:.1%}–{hi:.1%}) | {s['empty_sessions']} | {s['lost_valid']} ({row['lost_valid_share']:.2%}) | "
                  f"{s['dropped']} ({row['dropped_share']:.2%}) | {s['ttl_to_none']} | {s['date_gone']} | "
                  f"{s['delivered']} / {s['produced_final']} | {s['proposed']} | {s['retried']} | "
                  f"{s['tokens_in']} | {s['tokens_out']} | {s['usd']:.3f} | {100 * s['usd'] / n:.3f} |")
    if out_json:
        with open(out_json, 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False, indent=1)


if __name__ == '__main__':
    main()
