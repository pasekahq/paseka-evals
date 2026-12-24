#!/usr/bin/env python3
"""The labelled text files of data/ as the sessions of gardener-schema/night.py.

    chats.py data/dev.txt [...] > sessions.jsonl

A session opens with `=== ID LANG SOURCE SESSION`; `@YYYY-MM-DD HH:MM` sets the clock (each message
moves it a minute); `NAME: TEXT` is a message, NAME `owner` the owner; a line `+ KIND: GIST` or
`- KIND: GIST` labels the message above it: `+` a fact the garden must keep, `-` one it must not.
`+ KIND=KEY: GIST` in several sessions is one fact they repeat: the night may pack them into one call and write it once.
"""
import calendar
import json
import re
import sys
import time

CLOCK = '%Y-%m-%d %H:%M'
LABEL = re.compile(r'([+-]) ([a-z]+)(?:=([a-z-]+))?: (.+)')


def read(path):
    out, at = [], None
    with open(path, encoding='utf-8') as f:
        for n, line in enumerate(f, 1):
            line = line.rstrip('\n')
            if not line.strip() or line.startswith('#'):
                continue
            if line.startswith('=== '):
                sid, language, source, session = line[4:].split()
                out.append({'id': sid, 'language': language, 'shape': 'chat', 'source': source,
                            'session': session + '-' + sid, 'messages': [], 'items': []})
                continue
            s = out[-1]
            if line.startswith('@'):
                at = calendar.timegm(time.strptime(line[1:].strip(), CLOCK))
                continue
            label = LABEL.fullmatch(line)
            if label:
                sign, kind, same, gist = label.groups()
                s['items'].append({'item': f"{sid}.{len(s['items']) + 1}", 'keep': sign == '+', 'kind': kind,
                                   'message': len(s['messages']), 'gist': gist, 'same': same})
                continue
            who, sep, text = line.partition(': ')
            if not sep or at is None:
                raise SystemExit(f'{path}:{n}: not a message: {line[:60]}')
            s['messages'].append({'who': who, 'at': at, 'text': text})
            at += 60
    return out


def main():
    ids = set()
    for path in sys.argv[1:]:
        for s in read(path):
            if s['id'] in ids:
                raise SystemExit(f"{path}: session {s['id']} twice")
            ids.add(s['id'])
            print(json.dumps(s, ensure_ascii=False))


if __name__ == '__main__':
    main()
