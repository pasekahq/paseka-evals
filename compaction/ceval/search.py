"""``session_search`` over one session's journal, shaped like the engine's tool
(crates/engine/src/tools/session_search.rs): discovery by an FTS5-like AND match ranked by BM25,
deduplicated by session (so one hit window for the current session), ±5 messages around the hit cut
to 4,000 characters each, a 40-token snippet, bookends; scroll by ``around_message_id`` returns the
full messages of the window.

What is searchable follows the engine: messages the compaction archived (no longer in the live
set). Live messages are not, as in main. ``live_stubs_searchable`` makes the live messages whose
content a variant replaced by a stub searchable too: the companion change variant B needs for its
pointer to work (in main a scroll onto a live message is refused)."""

from __future__ import annotations

import json
import math
import re
from collections import Counter

MESSAGE_CHARS = 4000
BOOKEND_CHARS = 1200
HIT_WINDOW = 5
BOOKEND = 3
DEFAULT_WINDOW = 5
MAX_WINDOW = 20
SNIPPET_TOKENS = 40

_WORD = re.compile(r"\w+", re.UNICODE)

TOOL_SCHEMA = {
    "name": "session_search",
    "description": (
        "Search the conversation history stored in the local session DB, or scroll inside it. "
        "FTS5-backed retrieval; every shape returns actual messages. Messages compacted out of the "
        "live context of this session are archived and searchable.\n"
        "1) DISCOVERY - pass `query` (keywords; all must match): returns the best hit with ±5 messages "
        "around it (each cut to 4000 chars), its match_message_id and an FTS5 snippet. Defaults to "
        "role_filter='user,assistant'; pass role_filter='user,assistant,tool' or 'tool' to search tool "
        "output.\n"
        "2) SCROLL - pass `around_message_id` (and optionally `window`, 1-20, default 5): returns the "
        "full messages around that id."),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Search keywords (discovery shape)."},
            "role_filter": {"type": "string", "description": "Comma-separated roles: user, assistant, tool."},
            "session_id": {"type": "string", "description": "Session to read inside (optional; current session by default)."},
            "around_message_id": {"type": "integer", "description": "Scroll shape: message id to center on."},
            "window": {"type": "integer", "description": "Scroll shape: messages on each side (1-20)."},
        },
    },
}


def _role(m: dict) -> str:
    if m["role"] == "assistant":
        return "assistant"
    if any(b["type"] == "tool_result" for b in m["content"]):
        return "tool"
    return "user"


def message_text(m: dict) -> str:
    parts = []
    for b in m["content"]:
        if b["type"] == "text":
            parts.append(b.get("text") or "")
        elif b["type"] == "tool_result":
            parts.append(b.get("content") or "")
        elif b["type"] == "tool_use":
            parts.append(f"[tool call {b.get('name')}: {json.dumps(b.get('input'), ensure_ascii=False)[:400]}]")
    return "\n".join(p for p in parts if p)


class Index:
    def __init__(self, original: list[dict]):
        self.msgs = {m["n"]: m for m in original}
        self.order = [m["n"] for m in original]
        self.pos = {n: i for i, n in enumerate(self.order)}
        self.text = {n: message_text(m) for n, m in self.msgs.items()}
        self.roles = {n: _role(m) for n, m in self.msgs.items()}
        self.tokens = {n: [t.lower() for t in _WORD.findall(self.text[n])] for n in self.order}
        self.tf = {n: Counter(toks) for n, toks in self.tokens.items()}
        self.avgdl = sum(len(t) for t in self.tokens.values()) / max(len(self.tokens), 1)

    def searchable(self, live: list[dict], live_stubs_searchable: bool) -> set:
        live_content = {}
        for m in live:
            if m.get("n") is not None:
                live_content[m["n"]] = message_text(m)
        out = set()
        for n in self.order:
            if n not in live_content:
                out.add(n)
            elif live_stubs_searchable and live_content[n] != self.text[n]:
                out.add(n)
        return out


class Search:
    def __init__(self, index: Index, searchable: set):
        self.ix = index
        self.ok = searchable
        self.calls = 0

    def _shape(self, n, cut):
        text = self.ix.text[n]
        out = {"id": n, "role": self.ix.roles[n]}
        if cut and len(text) > cut:
            out["content"] = text[:cut]
            out["content_truncated"] = True
        else:
            out["content"] = text
        return out

    def _match(self, terms, roles):
        cands = [n for n in self.ix.order if n in self.ok and self.ix.roles[n] in roles]
        N = len(cands) or 1
        df = Counter()
        for n in cands:
            tf = self.ix.tf[n]
            for t in terms:
                if self._has(tf, t):
                    df[t] += 1
        hits = []
        for n in cands:
            tf = self.ix.tf[n]
            if not all(self._has(tf, t) for t in terms):
                continue
            dl = len(self.ix.tokens[n])
            score = 0.0
            for t in terms:
                f = self._freq(tf, t)
                idf = math.log(1 + (N - df[t] + 0.5) / (df[t] + 0.5))
                score += idf * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * dl / self.ix.avgdl))
            hits.append((score, n))
        hits.sort(key=lambda x: (-x[0], x[1]))
        return hits

    @staticmethod
    def _has(tf, t):
        if t.endswith("*"):
            p = t[:-1]
            return any(k.startswith(p) for k in tf)
        return t in tf

    @staticmethod
    def _freq(tf, t):
        if t.endswith("*"):
            p = t[:-1]
            return sum(v for k, v in tf.items() if k.startswith(p))
        return tf.get(t, 0)

    def _snippet(self, n, terms):
        toks = _WORD.findall(self.ix.text[n])
        low = [t.lower() for t in toks]
        at = next((i for i, t in enumerate(low) if any(t == q or (q.endswith("*") and t.startswith(q[:-1]))
                                                       for q in terms)), 0)
        a = max(at - SNIPPET_TOKENS // 2, 0)
        return ("..." if a else "") + " ".join(toks[a:a + SNIPPET_TOKENS]) + "..."

    def __call__(self, args: dict) -> str:
        self.calls += 1
        if args.get("around_message_id") is not None:
            try:
                n = int(args["around_message_id"])
            except (TypeError, ValueError):
                return json.dumps({"success": False, "error": "scroll requires integer around_message_id"})
            if n not in self.ix.pos:
                return json.dumps({"success": False, "error": f"around_message_id {n} not in session_id current"})
            if n not in self.ok:
                return json.dumps({"success": False, "error": "This message is in the current live context; "
                                   "it is already visible above, so there is nothing to scroll to."})
            w = max(1, min(int(args.get("window") or DEFAULT_WINDOW), MAX_WINDOW))
            i = self.ix.pos[n]
            ids = [x for x in self.ix.order[max(i - w, 0):i + w + 1] if x in self.ok]
            return json.dumps({"success": True, "mode": "scroll", "session_id": "current", "around_message_id": n,
                               "messages": [self._shape(x, None) for x in ids]}, ensure_ascii=False)
        query = (args.get("query") or "").strip()
        if not query:
            return json.dumps({"success": True, "mode": "browse", "sessions": [{"session_id": "current"}]})
        roles = {r.strip() for r in (args.get("role_filter") or "user,assistant").split(",") if r.strip()}
        terms = [t.lower() for t in re.findall(r"\w+\*?", query[:300]) if t.upper() not in ("AND", "OR", "NOT")]
        if not terms:
            return json.dumps({"success": True, "query": query, "results": [], "count": 0})
        hits = self._match(terms, roles)
        if not hits:
            return json.dumps({"success": True, "query": query, "results": [], "count": 0,
                               "sessions_searched": 1}, ensure_ascii=False)
        _, n = hits[0]
        ok_order = [x for x in self.ix.order if x in self.ok]
        j = ok_order.index(n)
        window = ok_order[max(j - HIT_WINDOW, 0):j + HIT_WINDOW + 1]
        ua = [x for x in ok_order if self.ix.roles[x] in ("user", "assistant")]
        res = {"session_id": "current", "snippet": self._snippet(n, terms), "detail": "full",
               "match_message_id": n,
               "bookend_start": [self._shape(x, BOOKEND_CHARS) for x in ua[:BOOKEND]],
               "bookend_end": [self._shape(x, BOOKEND_CHARS) for x in ua[-BOOKEND:]],
               "messages": [self._shape(x, MESSAGE_CHARS) for x in window],
               "messages_before": j - ok_order.index(window[0]), "messages_after": ok_order.index(window[-1]) - j}
        return json.dumps({"success": True, "query": query, "results": [res], "count": 1, "sessions_searched": 1},
                          ensure_ascii=False)
