#!/usr/bin/env python3
"""The items of one source kind of a raw export slice as the one JSON document a `--kind cli`
recipe of `paseka-connector-custom` maps (paseka ADR-0193 section 3).

  slice_export.py SLICE KIND [--after CURSOR] [--limit N]

KIND is `telegram`, `voice` or `notes`. It prints `{"entries": [...]}`, ordered by `cursor`: only
entries whose cursor is above `--after`, at most `--limit` of them. Each entry has `id` (the
item's external id), `text`, `at` (Unix seconds of the time it was said or written), `kind` (media
type), `bytes` (base64 of the source record), `cursor` and `record` (the file, and for Telegram the
message id, that holds the source record); a Telegram entry also has `who`. A malformed export
exits 2 with a message naming its file. Standard library only: it runs inside the connector's
unit with no network and read access to SLICE alone.
"""
import argparse
import base64
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

KINDS = ("telegram", "voice", "notes")
MEDIA = {
    "telegram": "application/vnd.paseka-evals.telegram-message+json",
    "voice": "application/vnd.paseka-evals.voice-transcript+json",
    "notes": "text/markdown",
}
NOTE_AT = re.compile(r"<!-- at: (\S+) -->")


class ExportError(Exception):
    """A slice file that does not follow the export layout; the message names the file."""


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def rfc3339(value, where: str) -> float:
    """Unix seconds of an RFC 3339 time with an offset."""
    if not isinstance(value, str):
        raise ExportError(f"{where}: at {value!r} is not an RFC 3339 string")
    try:
        t = datetime.fromisoformat(value)
    except ValueError:
        raise ExportError(f"{where}: at {value!r} is not RFC 3339") from None
    if t.tzinfo is None:
        raise ExportError(f"{where}: at {value!r} has no offset")
    return t.timestamp()


def cursor(at: float, external_id: str) -> str:
    """A key whose string order is the order of (at, external id)."""
    t = datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return f"{t}|{external_id}"


def entry(kind: str, external_id: str, at: float, text: str, record: dict, raw: bytes, who=None) -> dict:
    e = {"id": external_id, "text": text, "at": at, "kind": MEDIA[kind],
         "bytes": base64.b64encode(raw).decode(), "cursor": cursor(at, external_id), "record": record}
    if who is not None:
        e["who"] = who
    return e


def read_json(path: Path, rel: str):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise ExportError(f"{rel}: not UTF-8 JSON: {err}") from None


def message_text(m: dict, where: str) -> str:
    """The text of a Telegram message: its string or entity list, a sticker as its emoji, a
    forward marked with its origin."""
    raw = m.get("text", "")
    if isinstance(raw, str):
        text = raw
    elif isinstance(raw, list):
        parts = []
        for part in raw:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            else:
                raise ExportError(f"{where}: text entity {part!r} has no string text")
        text = "".join(parts)
    else:
        raise ExportError(f"{where}: text is neither a string nor an entity list")
    if m.get("media_type") == "sticker":
        emoji = m.get("sticker_emoji")
        text = f"[sticker {emoji}]" if emoji else "[sticker]"
    if not text.strip():
        raise ExportError(f"{where}: no text")
    if m.get("forwarded_from") is not None:
        text = f"[forwarded from {m['forwarded_from']}] {text}"
    return text


def telegram(root: Path) -> list[dict]:
    out = []
    for path in sorted((root / "telegram").glob("*/result.json")):
        chat = path.parent.name
        rel = path.relative_to(root).as_posix()
        export = read_json(path, rel)
        if not isinstance(export, dict) or not isinstance(export.get("messages"), list):
            raise ExportError(f"{rel}: no messages array")
        for m in export["messages"]:
            if not isinstance(m, dict) or not isinstance(m.get("id"), int):
                raise ExportError(f"{rel}: a message without an integer id")
            where = f"{rel}: message {m['id']}"
            if m.get("type") == "service":
                continue
            if m.get("type") != "message":
                raise ExportError(f"{where}: type {m.get('type')!r} is neither message nor service")
            try:
                at = int(m["date_unixtime"])
            except (KeyError, TypeError, ValueError):
                raise ExportError(f"{where}: no integer date_unixtime") from None
            if not isinstance(m.get("from"), str) or not m["from"]:
                raise ExportError(f"{where}: no from")
            out.append(entry("telegram", f"{chat}/{m['id']}", at, message_text(m, where),
                             {"file": rel, "message": m["id"]}, canonical({"chat": chat, "message": m}),
                             who=m["from"]))
    return out


def voice(root: Path) -> list[dict]:
    out = []
    for path in sorted((root / "voice").glob("*.json")):
        rel = path.relative_to(root).as_posix()
        t = read_json(path, rel)
        if not isinstance(t, dict):
            raise ExportError(f"{rel}: not a transcript object")
        for field, kind in (("id", str), ("lang", str), ("text", str), ("duration_s", (int, float))):
            if not isinstance(t.get(field), kind):
                raise ExportError(f"{rel}: no {field}")
        if t["id"] != path.stem:
            raise ExportError(f"{rel}: id {t['id']!r} is not the file name")
        if not t["text"].strip():
            raise ExportError(f"{rel}: empty text")
        out.append(entry("voice", t["id"], rfc3339(t.get("at"), rel), t["text"], {"file": rel}, canonical(t)))
    return out


def notes(root: Path) -> list[dict]:
    out = []
    for path in sorted((root / "notes").glob("*.md")):
        rel = path.relative_to(root).as_posix()
        raw = path.read_bytes()
        try:
            first, _, body = raw.decode("utf-8").partition("\n")
        except UnicodeDecodeError as err:
            raise ExportError(f"{rel}: not UTF-8: {err}") from None
        m = NOTE_AT.fullmatch(first.strip())
        if m is None:
            raise ExportError(f"{rel}: the first line is not <!-- at: RFC 3339 -->")
        text = body.strip()
        if not text:
            raise ExportError(f"{rel}: empty note")
        out.append(entry("notes", path.stem, rfc3339(m.group(1), rel), text, {"file": rel}, raw))
    return out


READERS = {"telegram": telegram, "voice": voice, "notes": notes}


def export(root: Path, kind: str, after: str | None = None, limit: int | None = None) -> dict:
    """The document of `kind` in the slice at `root` after the cursor `after`, at most `limit` entries."""
    if not (root / kind).is_dir():
        raise ExportError(f"{root / kind}: no such directory")
    entries = sorted(READERS[kind](root), key=lambda e: e["cursor"])
    if after is not None:
        entries = [e for e in entries if e["cursor"] > after]
    return {"entries": entries if limit is None else entries[:limit]}


def positive(text: str) -> int:
    n = int(text)
    if n < 1:
        raise argparse.ArgumentTypeError(f"{n} is not positive")
    return n


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="slice_export.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("slice", type=Path)
    ap.add_argument("kind", choices=KINDS)
    ap.add_argument("--after")
    ap.add_argument("--limit", type=positive)
    a = ap.parse_args(argv)
    try:
        doc = export(a.slice, a.kind, a.after, a.limit)
    except ExportError as err:
        print(f"slice_export.py: {err}", file=sys.stderr)
        return 2
    sys.stdout.write(json.dumps(doc) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
