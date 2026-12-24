"""Run stage c of the night gardener on the synthetic sessions as paseka main be81760b
(PR #1100) sends it, through the qb gateway on route `small`, and keep every raw
answer for offline scoring (score.py).

    python3 -I run.py SESSIONS.jsonl OUT.jsonl --effort default|medium --rep N [--workers 2]
                      [--limit K] [--route small] [--system main] [--pack]

One call is one unit of the queue (crates/engine/src/night/stages/queue.rs): by default one
session alone, as the engine sends a unit of at least PACK_SMALL estimated tokens or one whose
owner asks to remember; with --pack the units of each group in the engine's order
(inventory::spread), the small ones packed with the next small units of their group as
queue.rs pack() does (within DEFAULT_PACK_TOKENS, at most PACK_UNITS units and at most
MAX_TOKENS // PACK_ANSWER_TOKENS of them, #1097), each opened by its
line `Unit: ...` and the lines numbered across the whole input. The header is queue.rs header()
without a label: labels are only called when the units left pass the run's budget (label()).
Since #1097 the engine sends each unit of a pack whose answer hit max_tokens alone in the same
run (queue.rs split()); this harness does not replay that: the real engine's packs are measured
by a stage-c night on a throwaway stack instead.

Per call: the first call (A1) with QUEUE_SYSTEM. When the strictest reader (the d8aa01e3 rules)
rejects A1 or it hit max_tokens or was refused, two second calls are made: A2same, the same
prompt again (what the engine sends after max_tokens or a refusal, and what d8aa01e3 sent after
a malformed answer), and A2err, the prompt with the rejection appended as the engine's
retry_prompt() writes it (what 7cd8fffc sends after a malformed answer). The variants of
score.py are drawn from these shared calls. Resumable.
"""
import argparse
import json
import math
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gw  # noqa: E402
import parse  # noqa: E402
import prompt as prompts  # noqa: E402

MAX_TOKENS = 8192  # night.max_tokens default (crates/engine/src/night.rs DEFAULT_MAX_TOKENS)
MESSAGE_CHARS = 3000  # night.message_chars default
CUT_MARK = ' [...]'  # night/render.rs
HEAD_CHARS = 400  # inventory.rs: characters of each entry's head the stock reads
PACK_SMALL = 2500  # queue.rs
PACK_UNITS = 16  # queue.rs
PACK_TOKENS = 8000  # night.rs DEFAULT_PACK_TOKENS
PACK_ANSWER_TOKENS = 3500  # night.rs PACK_ANSWER_TOKENS (#1097)
OWNER_ROLES = ('user', 'owner', 'me')
REMEMBER_EN = ('remember that', 'remember this', 'please remember', 'keep in mind',
               'for future reference', 'note for the future')
REMEMBER_RU = ('запомни', 'запомнить', 'запиши себе', 'запиши, что', 'имей в виду', 'не забывай',
               'не забудь', 'на будущее')  # night/remember.ru.txt


def minute(at):
    return time.strftime('%Y-%m-%d %H:%M', time.gmtime(at))


def cut(text, chars):
    text = text.strip()
    return text[:chars] + CUT_MARK if len(text) > chars else text


def weight(text):
    return sum(4 if ord(c) < 128 else 7 for c in text)


def tokens_of(head, length):
    """inventory::tokens_of: a text of `length` characters weighed by its head."""
    if not head:
        return (length + 1) // 2
    return math.ceil(length * weight(head) / len(head) / 14)


def group_key(session):
    """inventory::key of an entry `session/<n>` of the session's source: its group and unit."""
    sess = session['session']
    if '/' in sess:
        return f"chat:{session['source']}:{sess.split('/', 1)[0]}"
    return f"chat:{session['source']}"


def remember(session):
    # the stock reads each entry's head only (HEAD_CHARS)
    return any(m['who'].lower() in OWNER_ROLES
               and any(k in m['text'][:HEAD_CHARS].lower() for k in REMEMBER_EN + REMEMBER_RU)
               for m in session['messages'])


def unit_tokens(session):
    return sum(tokens_of(m['text'][:HEAD_CHARS], min(len(m['text']), MESSAGE_CHARS))
               for m in session['messages'])


def spread(at, first):
    """inventory::spread: by time in bit-reversed order of places, units to remember first."""
    by_time = sorted(range(len(at)), key=lambda i: at[i])
    n = len(by_time)
    bits = (n - 1).bit_length() if n > 1 else 0
    if bits == 0:
        order = by_time
    else:
        order = []
        for i in range(1 << bits):
            r = int(format(i, f'0{bits}b')[::-1], 2)
            if r < n:
                order.append(by_time[r])
    return sorted(order, key=lambda i: not first[i])  # stable, as sort::sort_by


def packs(sessions):
    """The calls of queue.rs: per group in its unit order, a unit alone or a pack of small ones."""
    groups = {}
    for s in sessions:
        groups.setdefault(group_key(s), []).append(s)
    out = []
    for key in sorted(groups):
        units = groups[key]
        order = spread([min(m['at'] for m in u['messages']) for u in units], [remember(u) for u in units])
        queue = [units[i] for i in order]
        i = 0
        while i < len(queue):
            u = queue[i]
            i += 1
            pack = [u]
            if unit_tokens(u) < PACK_SMALL and not remember(u):
                total = unit_tokens(u)
                most = min(PACK_UNITS, MAX_TOKENS // PACK_ANSWER_TOKENS)
                while i < len(queue) and len(pack) < most:
                    o = queue[i]
                    if (unit_tokens(o) >= PACK_SMALL or remember(o) or o['source'] != u['source']
                            or total + unit_tokens(o) > PACK_TOKENS):
                        break
                    total += unit_tokens(o)
                    pack.append(o)
                    i += 1
            out.append(pack)
    return out


def transcript(units):
    """queue.rs header() and transcript_marked() of the units of one call (no label): the
    prompt, the line count and the line where each unit ends."""
    first = units[0]
    text = f"Source: {first['source']}\nGroup: {group_key(first)}\nFirst-hand: yes\n"
    if len(units) == 1:
        text += f"Unit: {first['session']}\n"
    else:
        text += f"Units: {len(units)} short units of the group, each opened by its line `Unit: ...`\n"
    text += '\n'
    n, ends = 0, []
    for u in units:
        for k, m in enumerate(u['messages']):
            n += 1
            mark = f"Unit: {u['session']}\n" if len(units) > 1 and k == 0 else ''
            who = f" {m['who']}:" if m['who'] else ''
            text += f"{mark}[{n}] {minute(m['at'])}{who} {cut(m['text'], MESSAGE_CHARS)}\n"
        ends.append(n)
    return text, n, ends


def retry_prompt(prompt, why):
    """extract.rs retry_prompt() of 7cd8fffc."""
    end = '' if not prompt or prompt.endswith('\n') else '\n'
    return (f'{prompt}{end}Your previous answer broke the output schema: {why}. Answer again with one '
            'JSON object in the schema of the system prompt and nothing else.\n')


def check(reply, count, **rules):
    """None when the reader with `rules` takes the reply, else a Malformed."""
    if reply['stop'] == 'max_tokens':
        return parse.Malformed('the answer hit max_tokens')
    if reply['stop'] == 'refusal':
        return parse.Malformed('the model refused')
    try:
        parse.parse_history(reply['text'], count, **rules)
        return None
    except parse.Malformed as e:
        return e


STRICTEST = {'strict': True, 'ttl_strict': True, 'date_strict': True}


def call(args, system, prompt, rid, key):
    for attempt in range(6):
        r = gw.turn(args.route, system, [('user', prompt)], MAX_TOKENS, f'{rid}-{attempt}',
                    effort=None if args.effort == 'default' else args.effort, session_key=key)
        if r['error'] is None and r['stop'] is not None:
            return r
        print(f'{rid}: {r["error"]}; retrying', file=sys.stderr, flush=True)
        time.sleep(min(120, 10 * 2 ** attempt))
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('sessions')
    ap.add_argument('out')
    ap.add_argument('--effort', default='default')
    ap.add_argument('--rep', type=int, required=True)
    ap.add_argument('--workers', type=int, default=2)
    ap.add_argument('--limit', type=int)
    ap.add_argument('--route', default='small')
    ap.add_argument('--system', default='main', help='a name of prompt.SYSTEMS')
    ap.add_argument('--pack', action='store_true', help='pack small units as queue.rs pack()')
    args = ap.parse_args()
    system = prompts.SYSTEMS[args.system]
    with open(args.sessions, encoding='utf-8') as f:
        sessions = [json.loads(line) for line in f]
    if args.limit:
        sessions = sessions[:args.limit]
    calls = packs(sessions) if args.pack else [[s] for s in sessions]
    shape = 'pack' if args.pack else 'unit'
    done = set()
    if os.path.exists(args.out):
        with open(args.out, encoding='utf-8') as f:
            for line in f:
                r = json.loads(line)
                done.add((tuple(r['ids']), r['effort'], r['rep'], r['system']))
    lock = threading.Lock()
    key = f'night-eval-{args.system}-{shape}-{args.effort}-{args.rep}'

    def one(units):
        ids = tuple(u['id'] for u in units)
        if (ids, args.effort, args.rep, args.system) in done:
            return
        prompt, count, ends = transcript(units)
        rid = f"ev-{shape[0]}-{args.effort[:3]}-{args.rep}-{ids[0]}"
        rec = {'route': args.route, 'id': ids[0], 'ids': list(ids), 'ends': ends, 'shape': shape, 'effort': args.effort,
               'rep': args.rep, 'system': args.system, 'messages': count, 'calls': {}}
        a1 = call(args, system, prompt, rid + '-a1', key)
        rec['calls']['A1'] = a1
        err = check(a1, count, **STRICTEST) if a1['error'] is None else parse.Malformed('gateway error')
        if err is not None and a1['error'] is None:
            engine = check(a1, count)  # None: the engine takes A1 and makes no second call
            rec['calls']['A2same'] = call(args, system, prompt, rid + '-a2s', key)
            rec['calls']['A2err'] = call(args, system, retry_prompt(prompt, (engine or err).why),
                                         rid + '-a2e', key)
            rec['A1_why'] = err.why
            rec['A1_detail'] = err.detail
            rec['A1_engine_why'] = engine.why if engine else None
        with lock, open(args.out, 'a', encoding='utf-8') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        print(f"{'+'.join(ids)} {args.effort} rep{args.rep}: {err.why if err else 'ok'}",
              file=sys.stderr, flush=True)

    print(f'{len(calls)} calls of {sum(len(c) for c in calls)} sessions ({shape})', file=sys.stderr, flush=True)
    with ThreadPoolExecutor(args.workers) as ex:
        list(ex.map(one, calls))


if __name__ == '__main__':
    main()
