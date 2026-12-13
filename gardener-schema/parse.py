"""A port of the stage c reader of paseka main (crates/engine/src/night/extract.rs: object, only,
optional_text, candidate, candidates, parse_history; zone::parse_utc) with the switches of the
eval's variants. Strict mode (no switch) is byte for byte the engine's rule: any candidate that
breaks the schema makes the whole answer Malformed.

Switches:
- drop_bad: a candidate that breaks the schema is dropped alone (counted), the rest are kept.
- ttl_none: an unknown ttl_kind (any string outside the TtlKind enum) reads as None.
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
ABOUT = {'owner', 'person', 'world', 'assistant', 'outsider'}
KEYS = ['entity', 'kind', 'fact', 'attribute', 'valid_from', 'valid_to', 'ttl_kind', 'confidence',
        'about', 'message']
MAX_SUMMARY_CHARS = 1200


class Malformed(Exception):
    """How an answer breaks the schema; `detail` names the key and value (eval only)."""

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
    b = text
    if len(b) < 10 or b[4] != '-' or b[7] != '-':
        return None
    if not (b[0:4].isascii() and b[0:4].isdigit() and b[5:7].isdigit() and b[8:10].isdigit()):
        return None
    y, m, d = int(b[0:4]), int(b[5:7]), int(b[8:10])
    if not 1 <= m <= 12 or not 1 <= d <= _month_len(y, m):
        return None
    day = _days_from_civil(y, m, d) * 86400
    if len(b) == 10:
        return day + 86399 if end_of_day else day
    mt = re.fullmatch(r'[Tt ](\d\d):(\d\d):(\d\d)(\.\d+)?(Z|z|[+-]\d\d:\d\d)', b[10:])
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


def _optional_text(m, key):
    v = m.get(key)
    if v is None:
        return None
    if isinstance(v, str):
        return v.strip() or None
    raise Malformed('candidate field is not a string', f'{key}={json.dumps(v, ensure_ascii=False)[:40]}')


def _required_text(m, key):
    v = _optional_text(m, key)
    if v is None:
        raise Malformed('candidate lacks entity, kind or fact', key)
    return v


def candidate(value, messages, ttl_none=False):
    """One candidate as a dict, or Malformed. `messages` is the transcript's message count."""
    if not isinstance(value, dict):
        raise Malformed('candidate is not an object')
    unknown = [k for k in value if k not in KEYS]
    if unknown:
        raise Malformed('candidate has an unknown key', f'key={unknown[0][:30]}')
    kind = _required_text(value, 'kind')
    if kind not in ENTITY_KINDS:
        raise Malformed('candidate kind is unknown', f'kind={kind[:30]}')
    ttl = _optional_text(value, 'ttl_kind')
    ttl_raw = ttl
    if ttl is not None and ttl not in TTL_KINDS:
        if ttl_none:
            ttl = None
        else:
            raise Malformed('candidate ttl_kind is unknown', f'ttl_kind={ttl[:40]}')

    def date(key, end):
        t = _optional_text(value, key)
        if t is None:
            return None
        at = parse_utc(t, end)
        if at is None or at < 0:
            raise Malformed('candidate date is not YYYY-MM-DD', f'{key}={t[:30]}')
        return at

    conf = value.get('confidence')
    if conf is not None:
        if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0.0 <= conf <= 1.0:
            raise Malformed('candidate confidence is not in [0, 1]', f'confidence={conf!r}'[:40])
    about = _optional_text(value, 'about')
    if about is None:
        raise Malformed('candidate lacks about')
    if about not in ABOUT:
        raise Malformed('candidate about is unknown', f'about={about[:30]}')
    n = value.get('message')
    if not (isinstance(n, int) and not isinstance(n, bool) and n >= 0):
        raise Malformed('candidate lacks its message number', f'message={json.dumps(n)[:20]}')
    if not 1 <= n <= messages:
        raise Malformed('candidate names a message not in the transcript', f'message={n} of {messages}')
    return {
        'entity': _required_text(value, 'entity'),
        'kind': kind,
        'fact': _required_text(value, 'fact'),
        'attribute': _optional_text(value, 'attribute'),
        'valid_from': date('valid_from', False),
        'valid_to': date('valid_to', True),
        'ttl_kind': ttl,
        'ttl_raw': ttl_raw,
        'confidence': conf,
        'about': about,
        'message': n,
    }


def parse_history(text, messages, drop_bad=False, ttl_none=False):
    """(summary, kept candidates, dropped [(index, Malformed)], produced count). Raises Malformed
    for an answer the variant cannot read."""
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
            kept.append(candidate(c, messages, ttl_none))
        except Malformed as e:
            if not drop_bad:
                e.detail = f'candidate {i + 1}: {e.detail or ""}'.strip()
                e.produced = len(cands)
                raise
            dropped.append((i, e))
    return summary, kept, dropped, len(cands)


def audit(text, messages):
    """Every candidate of an answer judged alone: (produced, [(index, why, detail) of the bad ones],
    [ttl values outside the prompt's 12 but inside the enum]). None when the answer is not a
    readable object with a candidates list."""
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
            got = candidate(c, messages)
            if got['ttl_kind'] is not None and got['ttl_kind'] not in TTL_PROMPT:
                off_prompt.append(got['ttl_kind'])
        except Malformed as e:
            bad.append((i, e.why, e.detail))
    return len(cands), bad, off_prompt
