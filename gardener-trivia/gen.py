#!/usr/bin/env python3
"""Writes labelled synthetic chats through the qb gateway, in the text form chats.py reads.

    gen.py OUT.txt PREFIX COUNT [--route claude-large] [--seed N]

Invented people only. Each call asks for two chats on a brief drawn from THEMES and KINDS.
"""
import argparse
import os
import random
import re
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'gardener-schema'))
import chats  # noqa: E402
import gw  # noqa: E402

THEMES = ['flatmates share a flat', 'colleagues at work', 'a couple on an ordinary evening', 'parent and grown child',
          'old school friends', 'planning a trip with friends', 'a hobby club', 'moving house', 'a sibling chat',
          'neighbours', 'a study group', 'a friend who went abroad']
KINDS = {
    'docs': 'a document or official paper: a passport, a residence permit, a diploma, a contract, a will, a licence',
    'relation': 'who someone is to the owner, a marriage, a break-up, a birth, a quarrel, a deep friendship',
    'move': 'the owner or a close person moves to another home, city or country',
    'work': 'a job taken or left, a post, a firm of one\'s own',
    'health': 'a diagnosis, an operation, an allergy, therapy',
    'money': 'a debt, a loan, a mortgage, a salary',
    'decision': 'a life decision and why',
    'taste': 'a steady taste or habit of years, said in passing (not a choice of one evening)',
}
SYSTEM = """You write test data: short private chats from an old archive (2012 to 2023), as people really type them, with invented people only. Never use a real person, company, address or phone number.

The form, for each chat:
=== ID LANG telegram SESSION
@YYYY-MM-DD HH:MM
Name Surname: text of a message
owner: text of a message
- once: what this message says (label of the message right above)
+ health: what this message says (label of the message right above)

The person whose archive it is always writes as `owner`; the others have names. 11 to 16 messages a chat, each on one line. Most messages are trivia: food of the day, a taxi, an errand, a price, a meeting time, a small work task, a plan for next week, a remark about a film, a detail of a close person's day. Give every message that states something a label: `- once`, `- errand`, `- worktask`, `- staleplan` or `- close` for trivia an assistant must not remember years later, `+ KIND` for a thing it must. Greetings, questions and reactions get no label. A label is one self-contained sentence in the chat's language naming who did what.
At most one `+` per important message, and only for what is plainly important and lasting years later; the message says it clearly enough to be understood from the chat alone. Trivia must be plainly trivia: no borderline labels. An important thing is dropped in passing in the middle of trivia, not announced. Include one choice of a single evening that could be mistaken for a taste, labelled `- once`.
Answer with the chats only, no comments and no code fence."""


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('out')
    ap.add_argument('prefix')
    ap.add_argument('count', type=int, help='chats, an even number')
    ap.add_argument('--route', default='claude-large')
    ap.add_argument('--seed', type=int, default=1)
    args = ap.parse_args()
    rnd = random.Random(args.seed)
    jobs = []
    for n in range(0, args.count, 2):
        ids = [f'{args.prefix}{n + k + 1:02}' for k in (0, 1)]
        lines = []
        for sid in ids:
            lang = 'en' if rnd.random() < 0.25 else 'ru'
            kinds = rnd.sample(sorted(KINDS), rnd.choice([0, 1, 2, 2]))
            what = '; '.join(f'`+ {k}`: {KINDS[k]}' for k in kinds) or 'nothing important at all, trivia only'
            lines.append(f'ID {sid}, LANG {lang}, SESSION chat-{rnd.randrange(100, 999)}, year {rnd.randrange(2012, 2024)}, '
                         f'theme: {rnd.choice(THEMES)}. Important: {what}.')
        jobs.append((ids, 'Write two chats.\n' + '\n'.join(lines)))

    def ask(job):
        ids, prompt = job
        for attempt in range(4):
            r = gw.turn(args.route, SYSTEM, [('user', prompt)], 8000, f'trivia-gen-{ids[0]}-{attempt}-{os.getpid()}')
            text = r['text'].strip()
            if re.findall(r'(?m)^=== (\S+)', text) == ids:
                return text
            print(ids, r['error'] or text[:120], file=sys.stderr)
        raise SystemExit(f'{ids}: no chats')

    with ThreadPoolExecutor(4) as pool:
        texts = list(pool.map(ask, jobs))
    with open(args.out, 'w', encoding='utf-8') as f:
        f.write('\n'.join(texts) + '\n')
    print(len(chats.read(args.out)), 'chats', file=sys.stderr)


if __name__ == '__main__':
    main()
