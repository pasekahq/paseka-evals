#!/usr/bin/env python3
"""The web helper of the stand, in the place of `paseka-web`: the search results and pages of `data.json` beside it,
without a network.

It reads the engine's request from stdin and answers as the real helper does, with exit status 1 for a failed call. Any
other query finds nothing, any other address is inaccessible and what is not a string is refused. Every call takes
`delay_s` and is a line of `calls.ndjson`: `op`, `asked` (the query, or the addresses, empty for an item that is none)
and `found` (the addresses it answered with).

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
    parts = urlsplit(url)
    return parts.netloc.lower(), parts.path.rstrip("/"), parts.query


def url_of(item) -> str:
    """The address of an item of `urls`: a string, or a search result. Empty for anything else."""
    if isinstance(item, dict):
        item = item.get("url") or item.get("href")
    return item.strip() if isinstance(item, str) else ""


def search(data: dict, query: str, limit: int) -> list[dict]:
    asked = query.lower()
    found = next((s["results"] for s in data["searches"] if all(w.lower() in asked for w in s["words"])), [])
    return [{**result, "position": number} for number, result in enumerate(found[:limit], 1)]


def failed(url: str, error: str) -> dict:
    return {"url": url, "title": "", "content": "", "error": error}


def extract(data: dict, urls: list[str]) -> list[dict]:
    """The pages found. Once an item is no address, every item has a result: the pages found fill those of the
    addresses in order, and an address left over has none."""
    pages = {address(page["url"]): page for page in data["pages"]}
    found = [{**pages[address(url)], "error": None} for url in urls if url and address(url) in pages]
    if all(urls):
        return found
    rest = iter(found)
    return [next(rest, None) or failed(url, "Extract backend returned no result for this URL") if url else
            failed("", f"Invalid URL item at index {index}: expected a URL string or an object with a string 'url' or "
                       "'href' field") for index, url in enumerate(urls)]


def pretty(value: dict) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False)


def answer(data: dict, request: dict) -> tuple[str, bool, dict]:
    """The helper's output, whether the call succeeded, and the line of the log."""
    if request["op"] == "search":
        asked, found = request["query"], []
        good = isinstance(asked, str)
        if good:
            found = search(data, asked, request["limit"])
            out = pretty({"success": True, "data": {"web": found}})
        else:
            # The real helper sends null on as a search without a query, which its vendor refuses in other words.
            out = pretty({"success": False, "error": f"Invalid value for option 'query': {asked}. Expected one of "
                                                     "[<class 'str'>]"})
    elif request["op"] == "extract":
        asked = [url_of(item) for item in request["urls"]]
        results = extract(data, asked)
        found = [page for page in results if page["error"] is None]
        good = bool(found)
        out = pretty({"results": results}) if results else json.dumps({
            "error": "Content was inaccessible or not found"})
    else:
        raise ValueError(f"unknown op {request['op']}")
    return out, good, {"op": request["op"], "asked": asked, "found": [item["url"] for item in found]}


def main() -> int:
    data = json.loads((HERE / "data.json").read_text("utf-8"))
    request = json.load(sys.stdin)
    time.sleep(data["delay_s"])
    out, good, call = answer(data, request)
    with (HERE / "calls.ndjson").open("a", encoding="utf-8") as log:
        log.write(json.dumps(call) + "\n")
    sys.stdout.write(out)
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
