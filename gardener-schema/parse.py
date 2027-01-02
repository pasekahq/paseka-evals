"""A port of the stage c reader of paseka 7cd8fffc (v0.1.4-nightly.20261224,
crates/engine/src/night/extract.rs: object, only, optional_text, candidate, candidates,
parse_history; zone::parse_utc) with switches that bring back the rules of d8aa01e3 (the
2026-12-13 run). With no switch it is the engine's rule: a candidate that breaks its schema is
dropped alone, an unknown ttl_kind reads as none, a valid_from or valid_to that is no full date
is absent, a date before 1970 is kept; only an answer that is no readable object is Malformed.
The keys of a candidate are those of v0.1.6-rc.1.

Switches (the d8aa01e3 rules, each alone):
- strict: any candidate that breaks the schema makes the whole answer Malformed.
- ttl_strict: an unknown ttl_kind breaks the candidate.
- date_strict: a valid_from or valid_to that is no full date, or before 1970, breaks the candidate.
"""
import json
import re

ENTITY_KINDS = {'person', 'place', 'event', 'item', 'preference', 'visit'}
# The C7 TtlKind enum: 15 wire values. The prompt lists 12 of them; never_cache, general and
# personal are accepted by the enum but not offered by the prompt.
TTL_KINDS = {'weather', 'never_cache', 'fx_rate', 'duty_pharmacy', 'news', 'price', 'availability',
             'timetable', 'opening_hours', 'contacts', 'product', 'law', 'place', 'general', 'personal'}
TTL_PROMPT = {'weather', 'fx_rate', 'duty_pharmacy', 'news', 'price', 'availability', 'timetable',
              'opening_hours', 'contacts', 'product', 'law', 'place'}
ABOUT = {'owner', 'person', 'world', 'assistant', 'outsider', 'moment', 'code'}
TYPES = ['milestone', 'work', 'relation', 'preference', 'state', 'event', 'place', 'decision',
         'contact', 'other']
KEYS = ['entity', 'kind', 'fact', 'attribute', 'valid_from', 'valid_to', 'ttl_kind', 'confidence',
        'about', 'message', 'retold', 'type', 'mine', 'matters', 'close', 'ended',
        'counterpart', 'takes_back']
MAX_SUMMARY_CHARS = 1200
MAX_SHOWN_CHARS = 32


class Malformed(Exception):
    """How an answer or a candidate breaks the schema; `detail` names the key and value."""

    def __init__(self, why, detail=None):
        super().__init__(why)
        self.why = why
        self.detail = detail


def _reject_constant(name):
    raise ValueError(name)


def _loads(text):
    # serde_json rejects NaN and Infinity, Python accepts them.
    return json.loads(text, parse_constant=_reject_constant)


def obj(text):
    text = text.strip()
    if text.startswith('```'):
        rest = text[3:]
        body = rest.split('\n', 1)[1] if '\n' in rest else ''
        body = body.rstrip()
        if not body.endswith('```'):
            raise Malformed('unclosed code fence')
        text = body[:-3].strip()
    try:
        value = _loads(text)
    except ValueError:
        raise Malformed('answer is not JSON') from None
    if not isinstance(value, dict):
        raise Malformed('answer is not a JSON object')
    return value


def _days_from_civil(y, m, d):
    y -= m <= 2
    era = (y if y >= 0 else y - 399) // 400
    yoe = y - era * 400
    doy = (153 * (m + (-3 if m > 2 else 9)) + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def _month_len(y, m):
    if m == 2:
        return 29 if (y % 4 == 0 and y % 100 != 0) or y % 400 == 0 else 28
    return 30 if m in (4, 6, 9, 11) else 31


def parse_utc(text, end_of_day):
    """zone::parse_utc: Unix seconds of a YYYY-MM-DD date or RFC 3339 time (negative before 1970)."""
    b = text
    if len(b) < 10 or b[4] != '-' or b[7] != '-':
        return None
    if not (b[0:4].isascii() and b[0:4].isdigit() and b[5:7].isascii() and b[5:7].isdigit()
            and b[8:10].isascii() and b[8:10].isdigit()):
        return None
    y, m, d = int(b[0:4]), int(b[5:7]), int(b[8:10])
    if not 1 <= m <= 12 or not 1 <= d <= _month_len(y, m):
        return None
    day = _days_from_civil(y, m, d) * 86400
    if len(b) == 10:
        return day + 86399 if end_of_day else day
    mt = re.fullmatch(r'[Tt ](\d\d):(\d\d):(\d\d)(\.\d+)?(Z|z|[+-]\d\d:\d\d)', b[10:], re.ASCII)
    if not mt:
        return None
    hh, mm, ss = int(mt[1]), int(mt[2]), int(mt[3])
    if hh > 23 or mm > 59 or ss > 60:
        return None
    zone = mt[5]
    offset = 0
    if zone not in ('Z', 'z'):
        oh, om = int(zone[1:3]), int(zone[4:6])
        if oh > 23 or om > 59:
            return None
        offset = (oh * 3600 + om * 60) * (-1 if zone[0] == '-' else 1)
    return day + hh * 3600 + mm * 60 + ss - offset


def _shown(v):
    """Dropped::new: a number or a boolean as is, a string of at most 32 characters, else null."""
    if isinstance(v, bool) or isinstance(v, (int, float)):
        return json.dumps(v)
    if isinstance(v, str) and len(v) <= MAX_SHOWN_CHARS:
        return v
    return 'null'


def _optional_text(m, key):
    v = m.get(key)
    if v is None:
        return None
    if isinstance(v, str):
        return v.strip() or None
    raise Malformed('candidate field is not a string', f'{key}={_shown(v)}')


def _required_text(m, key):
    v = _optional_text(m, key)
    if v is None:
        raise Malformed('candidate lacks entity, kind or fact', key)
    return v


def _u64(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def candidate(value, messages, ttl_strict=False, date_strict=False):
    """One candidate as a dict, or Malformed. `messages` is the transcript's line count."""
    if not isinstance(value, dict):
        raise Malformed('candidate is not an object')
    unknown = [k for k in value if k not in KEYS]
    if unknown:
        raise Malformed('candidate has an unknown key', f'key={unknown[0][:MAX_SHOWN_CHARS]}')
    kind = _required_text(value, 'kind')
    if kind not in ENTITY_KINDS:
        raise Malformed('candidate kind is unknown', f'kind={_shown(value.get("kind"))}')
    ttl_raw = _optional_text(value, 'ttl_kind')
    ttl = ttl_raw if ttl_raw in TTL_KINDS else None
    if ttl_raw is not None and ttl is None and ttl_strict:
        raise Malformed('candidate ttl_kind is unknown', f'ttl_kind={ttl_raw[:40]}')
    conf = value.get('confidence')
    if conf is not None:
        if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0.0 <= conf <= 1.0:
            raise Malformed('candidate confidence is not in [0, 1]', f'confidence={_shown(conf)}')
    about = _optional_text(value, 'about')
    if about is None:
        raise Malformed('candidate lacks about', 'about')
    if about not in ABOUT:
        raise Malformed('candidate about is unknown', f'about={_shown(value.get("about"))}')
    n = _u64(value.get('message'))
    if n is None:
        raise Malformed('candidate lacks its message number', f'message={_shown(value.get("message"))}')
    if not 1 <= n <= messages:
        raise Malformed('candidate names a message not in the transcript', f'message={n} of {messages}')
    entity = _required_text(value, 'entity')
    fact = _required_text(value, 'fact')
    attribute = _optional_text(value, 'attribute')

    def date(key, end):
        t = _optional_text(value, key)
        if t is None:
            return None, False
        at = parse_utc(t, end)
        if date_strict and (at is None or at < 0):
            raise Malformed('candidate date is not YYYY-MM-DD', f'{key}={t[:30]}')
        return at, at is None

    valid_from, from_gone = date('valid_from', False)
    valid_to, to_gone = date('valid_to', True)
    topic = _optional_text(value, 'type')
    matters = _u64(value.get('matters'))
    return {
        'entity': entity,
        'kind': kind,
        'fact': fact,
        'attribute': attribute,
        'valid_from': valid_from,
        'valid_to': valid_to,
        'date_gone': from_gone or to_gone,
        'pre_1970': any(at is not None and at < 0 for at in (valid_from, valid_to)),
        'ttl_kind': ttl,
        'ttl_raw': ttl_raw,
        'confidence': conf,
        'about': about,
        'message': n,
        'retold': value.get('retold') is True,
        'topic': topic if topic in TYPES else None,
        'mine': value.get('mine') if isinstance(value.get('mine'), bool) else None,
        'matters': None if matters is None else min(matters, 3),
        'close': value.get('close') is True,
        'ended': value.get('ended') is True,
        'counterpart': value.get('counterpart') is True,
        'takes_back': value.get('takes_back') is True,
    }


def parse_history(text, messages, strict=False, ttl_strict=False, date_strict=False):
    """(summary, kept candidates, dropped [(index, Malformed)], produced count). Raises Malformed
    for an answer the reader cannot take."""
    m = obj(text)
    unknown = [k for k in m if k not in ('summary', 'candidates')]
    if unknown:
        raise Malformed('answer has an unknown key', f'key={unknown[0][:30]}')
    summary = m.get('summary')
    if not isinstance(summary, str) or not summary.strip():
        raise Malformed('summary is not a text')
    summary = summary.strip()[:MAX_SUMMARY_CHARS]
    cands = m.get('candidates')
    if not isinstance(cands, list):
        raise Malformed('candidates is not a list')
    kept, dropped = [], []
    for i, c in enumerate(cands):
        try:
            kept.append(candidate(c, messages, ttl_strict, date_strict))
        except Malformed as e:
            if strict:
                e.detail = f'candidate {i + 1}: {e.detail or ""}'.strip()
                e.produced = len(cands)
                raise
            dropped.append((i, e))
    return summary, kept, dropped, len(cands)


def audit(text, messages):
    """Every candidate of an answer judged alone under the d8aa01e3 rules (ttl and date strict):
    (produced, [(index, why, detail) of the bad ones], [ttl values outside the prompt's 12 but
    inside the enum]). None when the answer is not a readable object with a candidates list."""
    try:
        m = obj(text)
    except Malformed:
        return None
    cands = m.get('candidates')
    if not isinstance(cands, list):
        return None
    bad, off_prompt = [], []
    for i, c in enumerate(cands):
        try:
            got = candidate(c, messages, ttl_strict=True, date_strict=True)
            if got['ttl_kind'] is not None and got['ttl_kind'] not in TTL_PROMPT:
                off_prompt.append(got['ttl_kind'])
        except Malformed as e:
            bad.append((i, e.why, e.detail))
    return len(cands), bad, off_prompt


def screen(c, retelling=False, least=(1, 2)):
    """None when the night proposes the kept candidate `c` to the garden (stages.rs proposal and
    queue.rs weigh, before the people ledger), else the reason the screen drops it."""
    if c['about'] in ('assistant', 'outsider', 'moment', 'code'):
        return c['about']
    if c['mine'] is False:
        return 'foreign'
    floor = least[1] if (c['retold'] or retelling) else least[0]
    if c['matters'] is not None and c['matters'] < floor:
        return 'minor'
    return None
