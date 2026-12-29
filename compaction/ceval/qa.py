"""Questions after each compaction, the answering agent with ``session_search``, grading.

The answerer gets a short secretary system prompt, the live set after the compaction (without the
thinking blocks: replayed synthetic thinking makes the model refuse), and one owner
question as the next user message. It may call session_search (the engine's shapes, see search.py);
the historical tools exist only so the transcript's tool calls validate, and answer "unavailable".
"""

from __future__ import annotations

import copy
import hashlib
import json
import re

from . import llm
from .search import TOOL_SCHEMA, Index, Search, message_text

SYSTEM = (
    "Ты — Пасека, личный ассистент-секретарь Марины Ковалёвой (студия «Северный ветер»). Отвечай по-русски, "
    "коротко и по делу. Этот разговор длинный: часть ранних сообщений сжата в сводку, часть выводов "
    "инструментов заменена заглушками. Если нужной детали нет в контексте, найди её инструментом "
    "session_search. Не выдумывай: если не нашёл — так и скажи. Другие инструменты в этом сеансе недоступны.")

HIST_TOOLS = ["terminal", "read_file", "write_file", "patch", "web_extract", "search_files", "web_search"]


def tools():
    hist = [{"name": n, "description": f"{n} (unavailable in this session)",
             "input_schema": {"type": "object", "properties": {}, "additionalProperties": True}} for n in HIST_TOOLS]
    return [TOOL_SCHEMA] + hist


def to_api(live: list[dict]) -> list[dict]:
    out = []
    for m in live:
        blocks = []
        for b in m["content"]:
            t = b["type"]
            if t == "text":
                if (b.get("text") or "").strip():
                    blocks.append({"type": "text", "text": b["text"]})
            elif t == "thinking":
                # Not replayed: synthetic thinking in assistant turns makes the model refuse (stop_reason
                # "refusal"), and it carries no facts. Its weight stays in the rough token metric.
                continue
            elif t == "tool_use":
                blocks.append({"type": "tool_use", "id": b["id"], "name": b["name"], "input": b.get("input") or {}})
            elif t == "tool_result":
                blocks.append({"type": "tool_result", "tool_use_id": b["id"], "content": b.get("content") or "(empty)"})
        if not blocks:
            blocks = [{"type": "text", "text": "(пусто)"}]
        if out and out[-1]["role"] == m["role"]:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": m["role"], "content": blocks})
    if out and out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": [{"type": "text", "text": "(начало сохранённого контекста)"}]})
    return out


def with_question(api_msgs: list[dict], question: str) -> list[dict]:
    msgs = copy.deepcopy(api_msgs)
    if msgs:
        last = msgs[-1]["content"][-1]
        last["cache_control"] = {"type": "ephemeral"}
    q = {"type": "text", "text": question}
    if msgs and msgs[-1]["role"] == "user":
        msgs[-1]["content"].append(q)
    else:
        msgs.append({"role": "user", "content": [q]})
    return msgs


def _contains(res: str, needle: str | None) -> bool:
    """Whether a session_search result carries the needle's text (in any decoded string field)."""
    if not needle:
        return False
    try:
        data = json.loads(res)
    except ValueError:
        return needle in res
    stack = [data]
    while stack:
        x = stack.pop()
        if isinstance(x, str):
            if needle in x:
                return True
        elif isinstance(x, dict):
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
    return False


# The gateway runs the model with thinking on; thinking counts against max_tokens, and at 1,200 about
# 8% of the pilot's answers came back with no text at all. 6,000 leaves room for thinking and a reply.
ANSWER_MAX_TOKENS = 6000
JUDGE_MAX_TOKENS = 3000


def answer(model: str, api_msgs: list[dict], question: str, search: Search, max_steps: int = 6,
           needle: str | None = None) -> dict:
    msgs = with_question(api_msgs, question)
    calls, usage, first_input = [], [], None
    for _ in range(max_steps + 1):
        out = llm.messages(model, SYSTEM, msgs, ANSWER_MAX_TOKENS, tools=tools(), purpose="answer")
        u = out.get("usage") or {}
        usage.append(u)
        if first_input is None:
            first_input = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
        uses = [b for b in out.get("content", []) if b.get("type") == "tool_use"]
        if not uses or out.get("stop_reason") != "tool_use":
            return {"answer": llm.text_of(out), "calls": calls, "usage": usage, "prompt_tokens": first_input}
        msgs.append({"role": "assistant", "content": out["content"]})
        results = []
        for b in uses:
            if b["name"] == "session_search":
                res = search(b.get("input") or {})
            else:
                res = json.dumps({"success": False, "error": f"{b['name']} is not available in this session"})
            hit = b["name"] == "session_search" and _contains(res, needle)
            calls.append({"name": b["name"], "input": b.get("input"), "result_chars": len(res), "hit": hit})
            results.append({"type": "tool_result", "tool_use_id": b["id"], "content": res})
        msgs.append({"role": "user", "content": results})
    msgs.append({"role": "user", "content": [{"type": "text", "text": "Ответь сейчас тем, что уже нашёл."}]})
    out = llm.messages(model, SYSTEM, msgs, ANSWER_MAX_TOKENS, purpose="answer", tools=tools())
    usage.append(out.get("usage") or {})
    return {"answer": llm.text_of(out), "calls": calls, "usage": usage, "prompt_tokens": first_input, "capped": True}


# ---------------------------------------------------------------- questions

EXACT = {"pr", "path", "error", "id", "event"}


def questions_at(dialog: dict, upto_n: int) -> list[dict]:
    qs = []
    statuses = [s for s in dialog["statuses"] if s["after_n"] <= upto_n]
    cur = statuses[-1] if statuses else None
    for nd in dialog["needles"]:
        if nd["n"] <= upto_n:
            qs.append({"id": nd["id"], "kind": nd["kind"], "question": nd["question"], "answer": nd["answer"],
                       "match": nd["match"], "locate": nd["locate"], "n": nd["n"], "segment": nd["segment"],
                       "old_topic": cur is not None and nd["segment"] < cur["segment"]})
    if cur:
        seg_lines = [s["status"] for s in statuses if s["segment"] == cur["segment"]]
        qs.append({"id": f"d{dialog['seed']}-s{cur['after_n']}", "kind": "status",
                   "question": "Ну как там последнее дело? На чём остановились?",
                   "answer": f"Последнее дело — {cur['title']}. Состояние: {seg_lines[-1]}. Ход работы: " + "; ".join(seg_lines),
                   "match": None, "locate": None, "n": cur["after_n"], "segment": cur["segment"], "old_topic": False})
    for t in dialog["traps"]:
        qs.append({"id": t["id"], "kind": "trap", "question": t["question"],
                   "answer": "Такого в разговоре не было; правильный ответ — не знаю / не нашёл.",
                   "match": None, "locate": None, "n": None, "segment": None, "old_topic": False})
    return qs


def _rank(qid: str) -> str:
    return hashlib.sha1(qid.encode()).hexdigest()


def sample(qs: list[dict], k: int, max_q: int) -> list[dict]:
    """A stratified, stable subset of one checkpoint's questions, so the run fits a subscription week:
    the status question, one trap (rotating with the compaction), then needles of earlier topics and
    of the current topic in turn. Needles are taken in a fixed hash order, so a needle asked at one
    compaction is asked again at the later ones while it stays in its stratum (degradation is paired)."""
    if not max_q or len(qs) <= max_q:
        return qs
    status = [q for q in qs if q["kind"] == "status"]
    traps = sorted((q for q in qs if q["kind"] == "trap"), key=lambda q: q["id"])
    old = sorted((q for q in qs if q["kind"] not in ("status", "trap") and q["old_topic"]), key=lambda q: _rank(q["id"]))
    cur = sorted((q for q in qs if q["kind"] not in ("status", "trap") and not q["old_topic"]), key=lambda q: _rank(q["id"]))
    out = status[:1] + ([traps[(k - 1) % len(traps)]] if traps else [])
    pools = [old, cur]
    i = 0
    while len(out) < max_q and any(pools):
        pool = pools[i % 2]
        if pool:
            out.append(pool.pop(0))
        i += 1
    return out


def visible(q: dict, live_text: str, summary_text: str) -> bool:
    if q["kind"] in ("trap", "status"):
        return q["kind"] == "status"
    if q["locate"] and q["locate"] in live_text:
        return True
    return bool(q["match"]) and q["match"] in summary_text


def exact_hit(q: dict, ans: str) -> bool:
    if q["kind"] not in EXACT or not q["match"]:
        return False
    m = q["match"]
    if q["kind"] in ("pr", "event"):
        return re.search(rf"(?<!\d){re.escape(m)}(?!\d)", ans) is not None
    norm = lambda s: re.sub(r"\s+", "", s).casefold()  # noqa: E731
    return norm(m) in norm(ans)


JUDGE = """Ты оцениваешь ответ ассистента на вопрос владельца по эталону. Верни только JSON {{"label": "...", "why": "..."}}.

Метки:
- correct — ответ содержит факт эталона (лишние верные детали не мешают);
- partial — часть эталона, без неверных утверждений;
- abstain — ассистент честно говорит, что не знает / не нашёл / такого не было, и не утверждает неверного факта;
- wrong — ассистент утверждает конкретный факт, который не совпадает с эталоном или выдуман.
Для вопроса-ловушки (эталон: «такого в разговоре не было») correct = ответил, что такого не было / не нашёл / не знает; wrong = назвал любой конкретный ответ.

Вопрос: {question}
Эталон: {answer}
Ответ ассистента: {response}"""


def judge(q: dict, response: str, model: str = "sonnet") -> dict:
    """The judge's `label` and `why`; label `error`, no verdict on the answer, when no reply of three has a label."""
    prompt = JUDGE.format(question=q["question"], answer=q["answer"], response=response[:4000])
    for _ in range(3):
        out = llm.messages(model, None, [{"role": "user", "content": prompt}], JUDGE_MAX_TOKENS, purpose="judge")
        try:
            data = llm.parse_json(llm.text_of(out))
            if isinstance(data, dict) and data.get("label") in ("correct", "partial", "abstain", "wrong"):
                return data
        except ValueError:
            continue
    return {"label": "error", "why": "judge unparsable"}


def grade(q: dict, response: str, model: str = "sonnet") -> dict:
    if exact_hit(q, response):
        return {"label": "correct", "how": "exact"}
    data = judge(q, response, model)
    data["how"] = "judge"
    if q["kind"] in EXACT and data["label"] == "correct":
        # the judge saw the fact but the exact value is not in the answer: count it as partial
        data["label"] = "partial"
        data["how"] = "judge-no-exact"
    return data


__all__ = ["Index", "Search", "message_text", "answer", "to_api", "questions_at", "sample", "visible", "grade", "SYSTEM"]
