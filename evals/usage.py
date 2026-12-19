"""`ceiling`: the Claude subscription's seven-day utilisation against a ceiling, read with the OAuth token.

The source is `GET /api/oauth/usage` of the Anthropic API, the endpoint Claude Code's `/usage` reads:
the runner holds only the token, and this endpoint answers without spending model tokens. Its
`seven_day.utilization` is a percentage of the weekly limit. Any failure to read it raises `InputError`.
"""

import json
import urllib.error
import urllib.request

from evals import InputError, records

URL = "https://api.anthropic.com/api/oauth/usage"
BETA = "oauth-2025-04-20"
TIMEOUT_S = 30
HINTS = {401: "the token is invalid or expired",
         403: "the token lacks the scope the endpoint needs (user:profile)",
         404: "no usage endpoint"}


def seven_day(token: str) -> float:
    """The seven-day utilisation in percent of the weekly limit."""
    request = urllib.request.Request(URL, headers={"Authorization": f"Bearer {token}", "anthropic-beta": BETA,
                                                   "User-Agent": "paseka-evals"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            body = response.read()
    except urllib.error.HTTPError as e:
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
