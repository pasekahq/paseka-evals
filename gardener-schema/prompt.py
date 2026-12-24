"""The stage c system prompts. `main` is QUEUE_SYSTEM of paseka main cbc69cdd (PR #1131,
crates/engine/src/night/extract.rs), copied verbatim into prompt_main.txt; `be81760b` is the
one before it (PR #1100, prompt_be81760b.txt); `7cd8fffc` is the
QUEUE_SYSTEM of v0.1.4-nightly.20261224 before #1098 (prompt_7cd8fffc.txt); `d8aa01e3` is the
HISTORY_SYSTEM of the 2026-12-13 run (prompt_d8aa01e3.txt), whose answers the reader of today
no longer takes (other keys); `fixed` is the eval-only variant of that prompt with two
sentences made explicit (message range, ttl_kind left out when none fits).

    python3 -I prompt.py --check PASEKA_CHECKOUT    exit 1 when `main` is not the checkout's QUEUE_SYSTEM
"""
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))


def _read(name):
    with open(os.path.join(_HERE, name), encoding='utf-8') as f:
        return f.read()


QUEUE_SYSTEM = _read('prompt_main.txt')
QUEUE_SYSTEM_BE81760B = _read('prompt_be81760b.txt')
QUEUE_SYSTEM_7CD8FFFC = _read('prompt_7cd8fffc.txt')
HISTORY_SYSTEM = _read('prompt_d8aa01e3.txt')

_MSG_OLD = '- message: the number of the message that states the fact.\n'
_MSG_NEW = ('- message: the number in brackets [n] of the transcript message that states the fact, '
            'from 1 to the number of the last message; numbers inside a message\'s text are never '
            'message numbers.\n')
_TTL_OLD = 'opening_hours, contacts, product, law, place.\n'
_TTL_NEW = ('opening_hours, contacts, product, law, place; leave ttl_kind out when none of these '
            'fits, never write another value.\n')
assert _MSG_OLD in HISTORY_SYSTEM and _TTL_OLD in HISTORY_SYSTEM
FIXED = HISTORY_SYSTEM.replace(_MSG_OLD, _MSG_NEW).replace(_TTL_OLD, _TTL_NEW)

SYSTEMS = {'main': QUEUE_SYSTEM, 'be81760b': QUEUE_SYSTEM_BE81760B,
           '7cd8fffc': QUEUE_SYSTEM_7CD8FFFC, 'd8aa01e3': HISTORY_SYSTEM, 'fixed': FIXED}

RUST = os.path.join('crates', 'engine', 'src', 'night', 'extract.rs')


def rust_const(source, name):
    """The value of `pub const NAME: &str = "..."` of a Rust source."""
    m = re.search(r'pub const ' + re.escape(name) + r': &str =\s*"((?:[^"\\]|\\.)*)"', source, re.S)
    if not m:
        raise SystemExit(f'{name} is not in the source')
    text = re.sub(r'\\\n\s*', '', m.group(1))
    escapes = {'n': '\n', 't': '\t', '"': '"', '\\': '\\', "'": "'"}
    return re.sub(r'\\(.)', lambda e: escapes[e.group(1)], text)


if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] != '--check':
        raise SystemExit(__doc__)
    with open(os.path.join(sys.argv[2], RUST), encoding='utf-8') as f:
        same = rust_const(f.read(), 'QUEUE_SYSTEM') == QUEUE_SYSTEM
    print('prompt_main.txt is the QUEUE_SYSTEM of the checkout' if same
          else 'prompt_main.txt differs from the QUEUE_SYSTEM of the checkout: copy it and rerun the eval')
    sys.exit(0 if same else 1)
