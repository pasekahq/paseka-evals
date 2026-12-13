"""Run stage c of the night gardener on the synthetic sessions, as paseka main does, through the
qb gateway on route `small`, and keep every raw answer for offline scoring (score.py).

    python3 -I run.py SESSIONS.jsonl OUT.jsonl --effort default|medium --rep N [--workers 4]
                      [--limit K] [--route small]

Per session: the first call (A1) with HISTORY_SYSTEM and the transcript as the engine renders
it. When the engine's strict reader rejects A1 (or it hit max_tokens or was refused), two second
calls are made: A2same, the same prompt again (what main does), and A2err, the prompt with the
rejection's text appended (the issue's proposed retry). The variants of score.py are drawn from
these shared calls, so every variant sees the same first answers. Resumable.
"""
import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gw  # noqa: E402
import parse  # noqa: E402
import prompt as prompts  # noqa: E402

MAX_TOKENS = 8192  # night.max_tokens default (crates/engine/src/night.rs)
MESSAGE_CHARS = 3000  # night.message_chars default
CUT_MARK = ' [...]'


def minute(at):
    return time.strftime('%Y-%m-%d %H:%M', time.gmtime(at))


def cut(text, chars):
    text = text.strip()
    return text[:chars] + CUT_MARK if len(text) > chars else text


def transcript(session):
    """crates/engine/src/night/render.rs: transcript() of one part."""
    msgs = session['messages']
    out = f"Source: {session['source']}\nSession: {session['session']}\n"
    ats = [m['at'] for m in msgs]
    out += f'Time (UTC): {minute(min(ats))} to {minute(max(ats))}\n'
    out += '\n'
    for n, m in enumerate(msgs, 1):
        out += f"[{n}] {minute(m['at'])} {m['who']}: {cut(m['text'], MESSAGE_CHARS)}\n"
    return out


def retry_prompt(prompt, err):
    # The same text as the experiment branch's stages.rs extract() (no value of the failure).
    return (prompt + f'\nYour previous answer to this input broke the output schema ({err.why}). '
            'Answer again with the whole JSON object, keeping every key and value to the schema.')


def strict_check(reply, count):
    """None when the engine's reader takes the reply, else a Malformed."""
    if reply['stop'] == 'max_tokens':
        return parse.Malformed('the answer hit max_tokens')
    if reply['stop'] == 'refusal':
        return parse.Malformed('the model refused')
    try:
        parse.parse_history(reply['text'], count)
        return None
    except parse.Malformed as e:
        return e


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
    ap.add_argument('--workers', type=int, default=4)
    ap.add_argument('--limit', type=int)
    ap.add_argument('--route', default='small')
    ap.add_argument('--system', default='main', help='main or a variant name of prompt.py')
    args = ap.parse_args()
    system = prompts.SYSTEMS[args.system]
    with open(args.sessions, encoding='utf-8') as f:
        sessions = [json.loads(line) for line in f]
    if args.limit:
        sessions = sessions[:args.limit]
    done = set()
    if os.path.exists(args.out):
        with open(args.out, encoding='utf-8') as f:
            for line in f:
                r = json.loads(line)
                done.add((r['id'], r['effort'], r['rep'], r['system']))
    lock = threading.Lock()
    key = f'night-eval-{args.system}-{args.effort}-{args.rep}'

    def one(s):
        if (s['id'], args.effort, args.rep, args.system) in done:
            return
        prompt = transcript(s)
        count = len(s['messages'])
        rid = f"ev-{args.system[:4]}-{args.effort[:3]}-{args.rep}-{s['id']}"
        rec = {'id': s['id'], 'effort': args.effort, 'rep': args.rep, 'system': args.system,
               'messages': count, 'calls': {}}
        a1 = call(args, system, prompt, rid + '-a1', key)
        rec['calls']['A1'] = a1
        err = strict_check(a1, count) if a1['error'] is None else parse.Malformed('gateway error')
        if err is not None and a1['error'] is None:
            rec['calls']['A2same'] = call(args, system, prompt, rid + '-a2s', key)
            rec['calls']['A2err'] = call(args, system, retry_prompt(prompt, err), rid + '-a2e', key)
            rec['A1_why'] = err.why
            rec['A1_detail'] = err.detail
        with lock, open(args.out, 'a', encoding='utf-8') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        print(f"{s['id']} {args.effort} rep{args.rep}: {err.why if err else 'ok'}", file=sys.stderr, flush=True)

    with ThreadPoolExecutor(args.workers) as ex:
        list(ex.map(one, sessions))


if __name__ == '__main__':
    main()
