"""Model calls through an Anthropic-compatible Messages endpoint on a subscription: by default the
local qb gateway front (``http://127.0.0.1:18790``, the token file the hive heads use), never an API
key. Retries on 429/5xx and connection errors; every call's usage is appended to a JSONL ledger so
the run's cost can be summed afterwards."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request

BASE_URL = os.environ.get("CEVAL_BASE_URL", "http://127.0.0.1:18790")
TOKEN_FILE = os.environ.get("CEVAL_TOKEN_FILE", os.path.expanduser("~/.config/paseka/secrets/hive-gateway.token"))
MODELS = {"sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"}

_lock = threading.Lock()
_ledger_path = None


class SetupError(RuntimeError):
    """The run is set up wrong (an API key in the environment, no token file, the gateway refusing the token): no
    call can succeed, so it stops the run instead of turning into a fallback summary."""


def check_setup() -> None:
    if os.environ.get("ANTHROPIC_API_KEY"):
        raise SetupError("unset ANTHROPIC_API_KEY: these runs use the subscription only")


def set_ledger(path: str) -> None:
    global _ledger_path
    _ledger_path = path


def _token() -> str:
    check_setup()
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError as e:
        raise SetupError(f"cannot read the token file: {e}") from None


def messages(model: str, system, msgs: list, max_tokens: int, tools=None, purpose: str = "",
             timeout: float = 600, retries: int = 10) -> dict:
    body = {"model": MODELS.get(model, model), "max_tokens": max_tokens, "messages": msgs}
    if system:
        body["system"] = system
    if tools:
        body["tools"] = tools
    data = json.dumps(body, ensure_ascii=False).encode()
    tok = _token()
    last = ""
    for attempt in range(retries + 1):
        req = urllib.request.Request(BASE_URL + "/v1/messages", data=data, headers={
            "content-type": "application/json", "authorization": "Bearer " + tok, "x-api-key": tok,
            "anthropic-version": "2023-06-01"})
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = json.load(r)
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}: {e.read()[:300]!r}"
            if e.code in (401, 403):
                raise SetupError(last) from None
            if e.code in (400, 404):
                raise RuntimeError(last) from None
            # 529 "the gateway runs its maximum number of turns": the shared gateway is full; back off long
            time.sleep(min(30 * (attempt + 1), 180))
            continue
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = f"{type(e).__name__}: {e}"
            time.sleep(min(10 * (attempt + 1), 60))
            continue
        usage = out.get("usage") or {}
        if _ledger_path:
            rec = {"t": round(t0), "s": round(time.time() - t0, 1), "model": body["model"], "purpose": purpose,
                   **{k: usage.get(k, 0) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                                   "cache_creation_input_tokens")}}
            with _lock, open(_ledger_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
        return out
    raise RuntimeError(f"model call failed after {retries + 1} attempts: {last}")


def text_of(out: dict) -> str:
    return "".join(b.get("text", "") for b in out.get("content", []) if b.get("type") == "text")


def summarizer(model: str = "sonnet", purpose: str = "summary"):
    """The engine's summary turn: one user message, no tools, no system prompt."""
    def call(prompt: str, max_tokens: int):
        try:
            out = messages(model, None, [{"role": "user", "content": prompt}], max_tokens, purpose=purpose)
        except SetupError:
            raise
        except RuntimeError:
            return None
        return text_of(out) or None
    return call


def parse_json(text: str):
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("\n") + 1:] if "\n" in text else text
    for o, c in (("{", "}"), ("[", "]")):
        i, j = text.find(o), text.rfind(c)
        if i != -1 and j > i:
            try:
                return json.loads(text[i:j + 1])
            except ValueError:
                continue
    raise ValueError("no JSON in: " + text[:200])
