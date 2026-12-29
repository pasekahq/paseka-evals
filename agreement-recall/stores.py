"""What the stores of a stopped stand hold: the journal, the archive, the garden and the notes of the assistant."""

import json
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path

# Words that any trace of an agreement about personal advice would have; the small talk has none of them.
TRACES = ("совет", "исследован", "обзор", "план", "advice", "research", "review")


def rows(path: Path, query: str) -> list[tuple]:
    if not path.exists():
        return []
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        return db.execute(query).fetchall()


def text_of(message: str) -> str:
    """The texts, tool calls and tool results of a journal message; the vendor's opaque blocks are left out."""
    blocks = json.loads(message)["content"]
    if isinstance(blocks, str):
        return blocks
    parts = []
    for block in blocks:
        if block["type"] == "text":
            parts.append(block["text"])
        elif block["type"] == "tool_use":
            parts.append(json.dumps(block["input"], ensure_ascii=False))
        elif block["type"] == "tool_result":
            parts.append(block["content"] if isinstance(block["content"], str)
                         else json.dumps(block["content"], ensure_ascii=False))
    return "\n".join(parts)


class Stores:
    """The stores under `state`, the state directory of a paseka whose daemons are stopped."""

    def __init__(self, state: Path):
        self.state = state

    def journal(self) -> list[str]:
        return [text_of(m) for m, in rows(self.state / "engine/journal.sqlite3",
                                          "select message from messages order by n")]

    def archive(self) -> list[str]:
        path = self.state / "memory/memory.archive"
        return [text for text, in rows(path, "select c0 from item_fts_content")] + [
            text for text, in rows(path, "select text from forest")]

    def facts(self) -> list[dict]:
        """Every fact of the garden, the closed ones too, and what still waits in it."""
        path = self.state / "garden/garden.sqlite3"
        facts = [{"id": id_, "entity": entity, "text": text, "source_kind": kind, "quote": quote,
                  "state": "past" if closed or superseded else "current"}
                 for id_, entity, text, kind, quote, closed, superseded in rows(
                     path, "select id, entity, text, source_kind, quote, valid_to, superseded_at from facts order by seq")]
        for candidate, outcome in rows(path, "select candidate, outcome from seedbed order by seq"):
            if outcome is None:
                found = json.loads(candidate)
                facts.append({"id": None, "entity": found.get("entity"), "text": found.get("fact"),
                              "source_kind": found.get("source_kind"), "quote": found.get("quote"), "state": "waiting"})
        for candidate, reason in rows(path, "select candidate, reason from edge_proposal where resolved_at is null"):
            found = json.loads(candidate) if candidate else {}
            facts.append({"id": None, "entity": found.get("entity"), "text": found.get("fact"),
                          "source_kind": found.get("source_kind"), "quote": found.get("quote"),
                          "state": f"digest: {reason}"})
        return facts

    def notes(self) -> dict[str, str]:
        """What the engine puts into every prompt: the assistant's own notes and the garden's core."""
        paths = [*sorted((self.state / "engine/brain/memories").glob("*.md")), self.state / "garden/core.md"]
        return {path.name: text for path in paths if path.exists() and (text := path.read_text("utf-8").strip())}

    def all(self) -> dict:
        return {"journal": self.journal(), "archive": self.archive(), "garden": self.facts(), "notes": self.notes()}


def traces(held: dict) -> list[str]:
    """Where `held`, the result of `Stores.all`, has a word of `TRACES`."""
    texts: Iterable[tuple[str, str]] = [
        *(("journal", text) for text in held["journal"]), *(("archive", text) for text in held["archive"]),
        *(("garden", f"{fact['text']} {fact['quote']}") for fact in held["garden"]),
        *((f"notes {name}", text) for name, text in held["notes"].items())]
    return [f"{where}: {text[:120]}" for where, text in texts if any(word in text.lower() for word in TRACES)]
