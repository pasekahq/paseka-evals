"""The slow path (catch-up after the fast answer): an LLM splits the message into sub-questions,
the garden is searched for each, an LLM keeps the facts the answer needs. Then a judge: given
the answer already sent and what the slow path added, must the sent answer be corrected?
And the labeller that builds a gold set from pooled candidates."""

from __future__ import annotations

import json
import time

from . import fusion, llm
from .garden import Fact
from .variants import engine_text

MAX_SUBQUERIES = 5
PER_QUERY_K = 10
MAX_CANDIDATES = 30
MAX_SELECTED = 5

DECOMPOSE_SYSTEM = (
    "You turn a user's chat message into search queries for their personal memory store (short "
    "facts about their life, people, projects, servers, plans). Output only JSON.")
DECOMPOSE_PROMPT = """Message (it may reply to a quoted earlier message):
<message>
{message}
</message>

Write 2 to {n} short search queries (3-8 words each), one per distinct thing the assistant would
need to recall from memory to answer well: people, projects, places, prior decisions, accounts,
numbers. Use the language of the message; keep names as written. No query for generic knowledge.
Answer: {{"queries": ["...", "..."]}}"""

SELECT_SYSTEM = ("You pick which remembered facts an assistant needs in context to answer a user's "
                 "message. Output only JSON.")
SELECT_PROMPT = """Message:
<message>
{message}
</message>

Facts found in memory (id: text):
{facts}

Pick at most {n} fact ids the assistant really needs to answer or act on this message correctly,
most important first. Skip facts that are only loosely related. If none is needed, return an
empty list. Answer: {{"ids": ["f1", "..."]}}"""

JUDGE_SYSTEM = ("You review an assistant's already-sent reply against facts found later. Output "
                "only JSON.")
JUDGE_PROMPT = """The user wrote:
<message>
{message}
</message>

The assistant already replied:
<reply>
{reply}
</reply>

Facts the assistant had while replying:
{fast}

Facts found only afterwards:
{new}

Should the assistant send a correction or addition now? Say yes only if a fact found afterwards
makes the reply wrong, or leaves out something the user clearly needs; not for nice-to-have
details or facts the reply already reflects.
Answer: {{"correct": true|false, "reason": "one sentence"}}"""

LABEL_SYSTEM = ("You label a retrieval evaluation set: which remembered facts an assistant needs to "
                "answer a user's message. Be strict and consistent. Output only JSON.")
LABEL_PROMPT = """User message (it may reply to a quoted earlier message):
<message>
{message}
</message>

Candidate facts from the user's memory store (id: text):
{facts}

Label:
- "needed": ids of facts an assistant should have in context to answer or act on this message
  well (it would mention, use or rely on them). Not facts that are merely on the same broad topic.
- "critical": 1 or 2 of the needed ids without which the answer would be wrong or miss the point.
  Empty only when "needed" is empty.
- "self": ids of facts that merely restate this very message (written down from it), whatever
  else they are; they are excluded from scoring.
- "topic": 2-5 English words naming the message's topic (no names of people).
If no candidate is needed, return empty lists.
Answer: {{"needed": [], "critical": [], "self": [], "topic": ""}}"""


def fact_lines(facts: list[Fact] | list[dict], limit: int = 400) -> str:
    out = []
    for f in facts:
        fid, text = (f.fact_id, f.text) if isinstance(f, Fact) else (f["fact_id"], f["text"])
        out.append(f"{fid}: {text[:limit]}")
    return "\n".join(out) or "(none)"


def usage_sum(calls: list[llm.Call]) -> dict:
    keys = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    return {k: sum(c.usage.get(k, 0) for c in calls) for k in keys}


def slow_path(msg: dict, garden, model: str) -> dict:
    t0 = time.perf_counter()
    message = engine_text(msg)
    d = llm.call(model, DECOMPOSE_SYSTEM, DECOMPOSE_PROMPT.format(message=message, n=MAX_SUBQUERIES))
    queries = []
    if d.ok and isinstance(d.data, dict):
        queries = [q for q in d.data.get("queries", []) if isinstance(q, str) and q.strip()][:MAX_SUBQUERIES]
    if not queries:
        queries = [msg["text"]]
    ts = time.perf_counter()
    results = garden.search_batch(queries, PER_QUERY_K)
    search_ms = (time.perf_counter() - ts) * 1000
    cands = [f for f, _ in fusion.rrf([r.facts for r in results])][:MAX_CANDIDATES]
    s = llm.call(model, SELECT_SYSTEM, SELECT_PROMPT.format(message=message, facts=fact_lines(cands), n=MAX_SELECTED))
    known = {f.fact_id for f in cands}
    selected = []
    if s.ok and isinstance(s.data, dict):
        selected = [i for i in s.data.get("ids", []) if i in known][:MAX_SELECTED]
    calls = [d, s]
    return {
        "id": msg["id"], "model": model, "queries": queries,
        "candidates": [{"fact_id": f.fact_id, "text": f.text} for f in cands],
        "selected": selected, "ok": d.ok and s.ok,
        "errors": [c.error for c in calls if not c.ok],
        "ms_total": round((time.perf_counter() - t0) * 1000, 1), "ms_search": round(search_ms, 1),
        "ms_llm_wall": round(d.wall_ms + s.wall_ms, 1), "ms_llm_api": round(d.api_ms + s.api_ms, 1),
        "usage": usage_sum(calls), "models_used": sorted({c.model for c in calls if c.model}),
    }


def judge(msg: dict, reply: str, fast: list[dict], new: list[dict], model: str) -> dict:
    c = llm.call(model, JUDGE_SYSTEM, JUDGE_PROMPT.format(
        message=engine_text(msg), reply=reply or "(no reply recorded)",
        fast=fact_lines(fast), new=fact_lines(new)))
    data = c.data if c.ok and isinstance(c.data, dict) else {}
    ok = isinstance(data.get("correct"), bool)  # an answer without a verdict is a failed call too
    return {"id": msg["id"], "model": model, "ok": ok, "correct": ok and data["correct"],
            "reason": data.get("reason", ""), "ms": round(c.wall_ms, 1), "usage": c.usage,
            "error": c.error or ("" if ok else f"no verdict: {c.text[:200]}")}


def label(msg: dict, candidates: list[dict], model: str) -> dict:
    c = llm.call(model, LABEL_SYSTEM, LABEL_PROMPT.format(message=engine_text(msg), facts=fact_lines(candidates, 600)))
    data = c.data if c.ok and isinstance(c.data, dict) else {}
    known = {f["fact_id"] for f in candidates}
    pick = lambda key: [i for i in data.get(key, []) if i in known]  # noqa: E731
    needed, critical, self_ = pick("needed"), pick("critical"), pick("self")
    needed = [i for i in needed if i not in self_]
    critical = [i for i in critical if i in needed][:2]
    return {"id": msg["id"], "ok": c.ok, "needed": needed, "critical": critical, "self": self_,
            "topic": data.get("topic", ""), "pool": len(candidates), "model": model,
            "usage": c.usage, "ms": round(c.wall_ms, 1), "error": c.error}


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)
