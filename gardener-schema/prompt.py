"""The stage c system prompts: `main` is HISTORY_SYSTEM of paseka main d8aa01e3
(crates/engine/src/night/extract.rs), copied verbatim into prompt_main.txt; `fixed` is an eval-only
variant with two sentences made explicit (message range, ttl_kind left out when none fits)."""
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(_HERE, 'prompt_main.txt'), encoding='utf-8') as _f:
    HISTORY_SYSTEM = _f.read()

_MSG_OLD = '- message: the number of the message that states the fact.\n'
_MSG_NEW = ('- message: the number in brackets [n] of the transcript message that states the fact, '
            'from 1 to the number of the last message; numbers inside a message\'s text are never '
            'message numbers.\n')
_TTL_OLD = 'opening_hours, contacts, product, law, place.\n'
_TTL_NEW = ('opening_hours, contacts, product, law, place; leave ttl_kind out when none of these '
            'fits, never write another value.\n')
assert _MSG_OLD in HISTORY_SYSTEM and _TTL_OLD in HISTORY_SYSTEM
FIXED = HISTORY_SYSTEM.replace(_MSG_OLD, _MSG_NEW).replace(_TTL_OLD, _TTL_NEW)

SYSTEMS = {'main': HISTORY_SYSTEM, 'fixed': FIXED}
