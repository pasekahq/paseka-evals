#!/usr/bin/env python3
"""The web helper of the stand, in the place of `paseka-web`: the search results and pages of `data.json` beside it,
without a network.

It reads the engine's request from stdin and answers as the real helper does, with exit status 1 for a failed call. Any
other query finds nothing and any other address is inaccessible. Every call takes `delay_s` and is a line of
`calls.ndjson`: `op`, `asked` (the query or the addresses) and `found` (the addresses it answered with).

`data.json` is {"delay_s": S, "searches": [{"words": [...], "results": [{"url", "title", "description"}]}],
"pages": [{"url", "title", "content"}]}. A search is of the first entry whose words are all in the query.
"""

import json
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent


def address(url: str) -> tuple[str, str, str]:
    """What makes two spellings of a URL the same page here: neither the scheme nor a slash at the end."""
    parts = urlsplit(url.strip())
    return parts.netloc.lower(), parts.path.rstrip("/"), parts.query


def url_of(item) -> str:
    """The address of an item of `urls`: a string, or a search result."""
    if isinstance(item, dict):
        item = item.get("url") or item.get("href")
    return item if isinstance(item, str) else ""


def search(data: dict, query: str, limit: int) -> list[dict]:
    asked = query.lower()
    found = next((s["results"] for s in data["searches"] if all(w.lower() in asked for w in s["words"])), [])
    return [{**result, "position": number} for number, result in enumerate(found[:limit], 1)]


def extract(data: dict, urls: list[str]) -> list[dict]:
    pages = {address(page["url"]): page for page in data["pages"]}
    return [{**pages[address(url)], "error": None} for url in urls if address(url) in pages]


def answer(data: dict, request: dict) -> tuple[str, dict]:
    """The helper's output and the line of the log."""
    if request["op"] == "search":
        asked = request["query"]
        found = search(data, asked, request["limit"])
        out = json.dumps({"success": True, "data": {"web": found}}, indent=2, ensure_ascii=False)
    elif request["op"] == "extract":
        asked = [url_of(item) for item in request["urls"]]
        found = extract(data, asked)
        out = json.dumps({"results": found} if found else {"error": "Content was inaccessible or not found"},
                         indent=2 if found else None, ensure_ascii=False)
    else:
        raise ValueError(f"unknown op {request['op']}")
    return out, {"op": request["op"], "asked": asked, "found": [item["url"] for item in found]}


def main() -> int:
    data = json.loads((HERE / "data.json").read_text("utf-8"))
    request = json.load(sys.stdin)
    time.sleep(data["delay_s"])
    out, call = answer(data, request)
    with (HERE / "calls.ndjson").open("a", encoding="utf-8") as log:
        log.write(json.dumps(call) + "\n")
    sys.stdout.write(out)
    return 1 if call["op"] == "extract" and not call["found"] else 0


if __name__ == "__main__":
    sys.exit(main())
