"""What a measured answer keeps of its turn: the text the model was really shown, and the tokens."""

import json

from turn_row import USAGE_FIELDS


def result_text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content if isinstance(b, dict))


def shown_in(turns: list[dict], notes: dict[str, str]) -> dict:
    """The conversation, the notes in the system prompt and the tool calls with their results, as the last request of a
    turn has them. `notes` are those of the state the turn began with; only the ones the prompt really holds are kept."""
    if not turns:
        return {"conversation": [], "notes": {}, "tools": []}
    request = turns[-1]["request"]
    system = request.get("system") or ""
    system = system if isinstance(system, str) else "\n".join(b.get("text", "") for b in system)
    conversation, calls, by_id = [], [], {}
    for message in request["messages"]:
        blocks = message["content"]
        blocks = [{"type": "text", "text": blocks}] if isinstance(blocks, str) else blocks
        for block in blocks:
            if block["type"] == "text":
                conversation.append({"role": message["role"], "text": block["text"]})
            elif block["type"] == "tool_use":
                calls.append({"name": block["name"], "input": block["input"], "result": None})
                by_id[block["id"]] = calls[-1]
            elif block["type"] == "tool_result":
                call = by_id.get(block.get("id") or block.get("tool_use_id"))
                if call:
                    call["result"] = result_text(block["content"])
    return {"conversation": conversation, "notes": {n: t for n, t in notes.items() if t in system}, "tools": calls}


def seen(shown: dict, line: str) -> str | None:
    """Where the model was shown `line` of the earlier conversation: `conversation`, `notes`, the name of a tool, or
    None."""
    if any(line in said["text"] for said in shown["conversation"]):
        return "conversation"
    if any(line in text for text in shown["notes"].values()):
        return "notes"
    escaped = json.dumps(line, ensure_ascii=False)[1:-1]
    for call in shown["tools"]:
        # A search marks the words it found inside the line.
        result = (call["result"] or "").replace(">>>", "").replace("<<<", "")
        if line in result or escaped in result:
            return call["name"]
    return None


def tokens_in(requests: list[dict] | None) -> dict | None:
    counted = [r for r in requests or [] if r["input_tokens"] is not None]
    return {f"{name}_tokens": sum(r[f"{name}_tokens"] for r in counted) for name in USAGE_FIELDS} if counted else None
