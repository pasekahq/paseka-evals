"""`ceiling`: the Claude subscription's seven-day utilisation against a ceiling, read with the OAuth token.

Two sources, in this order:

1. `GET /api/oauth/usage` of the Anthropic API, the endpoint Claude Code's `/usage` reads. It spends no
   model tokens, and its `seven_day.utilization` is a percentage of the weekly limit. It needs the token
   scope `user:profile`, which the token of `claude setup-token` (scope `user:inference` only) lacks: it
   answers 403 then.
2. On that 403 only: one `POST /v1/messages` of one output token on the newest Haiku the token lists
   (`GET /v1/models`, else PROBE_MODEL), whose answer carries the subscription's unified rate limit in the
   header HEADER, the one Claude Code reads. The header is a share of the weekly limit (0..1); a value above
   1 is read as a percentage already. The header is read from an error answer too (a 429 at the limit).

Any failure to read a number raises `InputError`, so the run stops.
"""

import json
import urllib.error
import urllib.request

from evals import InputError, records

URL = "https://api.anthropic.com/api/oauth/usage"
MESSAGES_URL = "https://api.anthropic.com/v1/messages"
MODELS_URL = "https://api.anthropic.com/v1/models"
HEADER = "anthropic-ratelimit-unified-7d-utilization"
BETA = "oauth-2025-04-20"
API_VERSION = "2023-06-01"
# A subscription token on the Messages API is accepted with the system prompt of Claude Code.
SYSTEM = "You are Claude Code, Anthropic's official CLI for Claude."
PROBE_MODEL = "claude-haiku-4-5"
TIMEOUT_S = 30
HINTS = {401: "the token is invalid or expired",
         403: "the token lacks the scope the endpoint needs (user:profile)",
         404: "no usage endpoint"}


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "anthropic-beta": BETA, "anthropic-version": API_VERSION,
            "User-Agent": "paseka-evals"}


class _NoScope(Exception):
    """The usage endpoint answered 403: the token has no `user:profile` scope."""


def seven_day(token: str) -> float:
    """The seven-day utilisation in percent of the weekly limit."""
    try:
        return _usage_endpoint(token)
    except _NoScope:
        return _probe(token)


def _usage_endpoint(token: str) -> float:
    request = urllib.request.Request(URL, headers=_headers(token))
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            body = response.read()
    except urllib.error.HTTPError as e:
        if e.code == 403:
            raise _NoScope from e
        hint = HINTS.get(e.code, "unexpected status")
        raise InputError(f"cannot read the weekly usage from {URL}: HTTP {e.code}, {hint}") from e
    except (urllib.error.URLError, OSError) as e:
        raise InputError(f"cannot read the weekly usage from {URL}: {e}") from e
    try:
        data = json.loads(body)
    except (UnicodeDecodeError, ValueError) as e:
        raise InputError(f"cannot read the weekly usage from {URL}: the answer is not JSON") from e
    week = data.get("seven_day") if isinstance(data, dict) else None
    value = week.get("utilization") if isinstance(week, dict) else None
    if not records.is_number(value) or value < 0:
        raise InputError(f"cannot read the weekly usage from {URL}: no non-negative seven_day.utilization")
    return float(value)


def probe_model(token: str) -> str:
    """The newest Haiku of the token's model list (newest first), else PROBE_MODEL."""
    request = urllib.request.Request(MODELS_URL, headers=_headers(token))
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            data = json.loads(response.read())
    except (urllib.error.URLError, OSError, UnicodeDecodeError, ValueError):
        return PROBE_MODEL
    models = data.get("data") if isinstance(data, dict) else None
    for m in models if isinstance(models, list) else []:
        mid = m.get("id") if isinstance(m, dict) else None
        if isinstance(mid, str) and "haiku" in mid:
            return mid
    return PROBE_MODEL


def _probe(token: str) -> float:
    where = f"the header {HEADER} of {MESSAGES_URL} (the usage endpoint answered 403: no user:profile scope)"
    model = probe_model(token)
    body = json.dumps({"model": model, "max_tokens": 1, "system": SYSTEM,
                       "messages": [{"role": "user", "content": "ok"}]}).encode()
    request = urllib.request.Request(MESSAGES_URL, data=body, method="POST",
                                     headers={**_headers(token), "content-type": "application/json"})
    status = None
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            headers = response.headers
    except urllib.error.HTTPError as e:
        headers, status = e.headers, e.code
    except (urllib.error.URLError, OSError) as e:
        raise InputError(f"cannot read the weekly usage from {where}: {e}") from e
    raw = headers.get(HEADER) if headers is not None else None
    if raw is None:
        seen = sorted(k.lower() for k in (headers.keys() if headers is not None else [])
                      if k.lower().startswith("anthropic-ratelimit-unified"))
        got = f"HTTP {status}" if status else "HTTP 2xx"
        raise InputError(f"cannot read the weekly usage from {where}: {got} on model {model} without the header; "
                         f"unified headers there: {', '.join(seen) or 'none'}")
    try:
        value = float(raw)
    except ValueError as e:
        raise InputError(f"cannot read the weekly usage from {where}: {raw!r} is not a number") from e
    if not records.is_number(value) or value < 0:
        raise InputError(f"cannot read the weekly usage from {where}: {raw!r} is not a non-negative number")
    return value * 100 if value <= 1 else value
