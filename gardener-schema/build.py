"""Turn the generator's output into the eval set: one session per line with an id, the archive
source and session key, and message times (UTC), deterministic from the seed.

    python3 -I build.py GENERATED.jsonl [GENERATED.jsonl ...] SESSIONS.jsonl
"""
import calendar
import json
import random
import sys


def main():
    srcs, dst = sys.argv[1:-1], sys.argv[-1]
    rows = []
    calls = []
    for src in srcs:
        with open(src, encoding='utf-8') as f:
            calls.extend(json.loads(line) for line in f)
    calls.sort(key=lambda r: r['call'])
    for call in calls:
        for k, s in enumerate(call['sessions']):
            shape = call['shapes'][k]
            sid = f"{call['call']:03d}-{k + 1}"
            rng = random.Random(4242 + 10 * call['call'] + k)  # stable whatever the order of calls
            notes = shape in ('notes2', 'notes3', 'journal', 'library')
            start = calendar.timegm((2026, rng.randint(3, 11), rng.randint(1, 28), rng.randint(6, 22),
                                     rng.randint(0, 59), 0))
            at, msgs = start, []
            for m in s['messages']:
                msgs.append({'who': m['who'], 'at': at, 'text': m['text']})
                at += rng.randint(0, 3) * 60 if notes else rng.randint(1, 25) * 60
            rows.append({
                'id': sid, 'language': call['language'], 'shape': shape, 'theme': call['themes'][k],
                'source': 'legacy-library-notes' if notes else 'dialogue',
                'session': f"notes/{s.get('title', sid)}" if notes else f'tg-dm-1000{call["call"]:03d}{k}',
                'messages': msgs,
            })
    with open(dst, 'w', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    print(len(rows), 'sessions')


if __name__ == '__main__':
    main()
