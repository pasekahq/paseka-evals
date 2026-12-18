"""A loopback fake of Google's token endpoint, Gmail and Calendar that serves the `mail/` and
`calendar/` of a raw export slice to `paseka-connectors-https` built with its
`connectors-loopback-http` switch (paseka ADR-0191 sections 9 and 13).

The slice is its own present: `newer_than:` and `timeMin` select every message and event. A read
without the access token the fake issued for the stash grant of `SECRETS` answers 401.
"""
import base64
import email
import email.policy
import email.utils
import html
import json
import re
import threading
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from slice_export import ExportError, rfc3339

MESSAGES = "/gmail/v1/users/me/messages"
EVENTS = "/calendar/v3/calendars/primary/events"
TOKEN = "/token"
# The ids the pinned connectors accept: Gmail's lowercase hex, an event's letters, digits, _ and -.
MESSAGE_ID = re.compile(r"[0-9a-f]{1,64}")
EVENT_ID = re.compile(r"[A-Za-z0-9_-]{1,512}")
SCOPE = "https://www.googleapis.com/auth/gmail.modify https://www.googleapis.com/auth/calendar"
CLIENT = {"client_id": "slice-id-0000.apps.googleusercontent.com", "client_secret": "slice-secret-0000"}
REFRESH = "slice-refresh-0000"
ACCESS = "slice-access-0000"
SECRETS = {
    "GOOGLE_OAUTH_CLIENT": json.dumps({"web": {**CLIENT, "redirect_uris": []}}),
    "GOOGLE_OAUTH_TOKEN": json.dumps({"refresh_token": REFRESH, "scope": SCOPE}),
}
SNIPPET = 200


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def snippet(message: email.message.EmailMessage) -> str:
    """Gmail's `snippet`: the start of the plain or else the HTML body as one escaped line."""
    part = message.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_subtype() == "html":
        parser = _Text()
        parser.feed(text)
        text = " ".join(parser.parts)
    return html.escape(" ".join(text.split())[:SNIPPET])


def messages(root: Path) -> list[dict]:
    """Every `mail/<id>.eml` of the slice at `root` as Gmail keeps it, newest first: `id`,
    `internalDate` (its `Date` in ms), `raw` bytes, `snippet` and `file`."""
    out = []
    for path in sorted((root / "mail").glob("*")):
        rel = path.relative_to(root).as_posix()
        if path.suffix != ".eml" or MESSAGE_ID.fullmatch(path.stem) is None:
            raise ExportError(f"{rel}: not mail/<lowercase hex id>.eml")
        raw = path.read_bytes()
        message = email.message_from_bytes(raw, policy=email.policy.default)
        defects = [d for part in message.walk() for d in part.defects]
        if defects:
            raise ExportError(f"{rel}: not an RFC 5322 message: {defects[0].__class__.__name__}")
        if not message["From"]:
            raise ExportError(f"{rel}: no From")
        try:
            date = email.utils.parsedate_to_datetime(message["Date"])
        except (TypeError, ValueError):
            raise ExportError(f"{rel}: no Date with a time zone") from None
        if date.tzinfo is None:
            raise ExportError(f"{rel}: no Date with a time zone")
        out.append({"id": path.stem, "internalDate": round(date.timestamp() * 1000), "raw": raw,
                    "snippet": snippet(message), "file": rel})
    return sorted(out, key=lambda m: (m["internalDate"], m["id"]), reverse=True)


def changes(root: Path) -> list[dict]:
    """The Event resources of `calendar/events.json` of the slice at `root` in the order they
    changed, by `updated`; a later version of an event has a newer `updated`."""
    rel = "calendar/events.json"
    try:
        events = json.loads((root / rel).read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise ExportError(f"{rel}: not UTF-8 JSON: {err}") from None
    if not isinstance(events, list):
        raise ExportError(f"{rel}: not a list of events")
    seen = set()
    for n, event in enumerate(events):
        if not isinstance(event, dict) or not isinstance(event.get("id"), str) \
                or EVENT_ID.fullmatch(event["id"]) is None:
            raise ExportError(f"{rel}: event {n} has no id of letters, digits, _ and -")
        updated = rfc3339(event.get("updated"), f"{rel}: event {event['id']} updated")
        if (event["id"], updated) in seen:
            raise ExportError(f"{rel}: event {event['id']} has two versions updated at {event['updated']}")
        seen.add((event["id"], updated))
    return sorted(events, key=lambda e: rfc3339(e["updated"], rel))


def latest(events: list[dict]) -> list[dict]:
    """The last version of each event of `events`, in the order of those versions."""
    out: list[dict] = []
    for event in events:
        out = [e for e in out if e["id"] != event["id"]] + [event]
    return out


def records(root: Path) -> dict[tuple[str, str], dict]:
    """Per `(source, external id)` of the `gmail` and `calendar` connectors the slice record it
    comes from: the `.eml` file, or the events file with the event's id and `updated`."""
    out = {("gmail", m["id"]): {"file": m["file"]} for m in messages(root)}
    for e in latest(changes(root)):
        out[("calendar", e["id"])] = {"file": "calendar/events.json", "event": e["id"], "updated": e["updated"]}
    return out


class FakeGoogle:
    """The fake on `127.0.0.1:port`, listing `page` entries a page; `calls` keeps each request's
    method and path without its query."""

    def __init__(self, root: Path, page: int = 2) -> None:
        self.messages = messages(root)
        self.changes = changes(root)
        self.page = page
        self.calls: list[str] = []
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                self.reply(*fake.get(self.path, self.headers.get("Authorization")))

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                self.reply(*fake.post(self.path, body))

            def reply(self, status: int, answer: dict) -> None:
                data = json.dumps(answer, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=UTF-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args) -> None:
                pass

        # A TCP server, not `HTTPServer`, whose bind asks DNS for the host's name.
        self.server = ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __enter__(self) -> "FakeGoogle":
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()

    def note(self, method: str, route: str) -> None:
        with self.lock:
            self.calls.append(f"{method} {route}")

    def post(self, path: str, body: str) -> tuple[int, dict]:
        route = urlsplit(path).path
        self.note("POST", route)
        if route != TOKEN:
            return error(404, "NOT_FOUND")
        form = {k: v[0] for k, v in parse_qs(body).items()}
        want = {"grant_type": "refresh_token", "refresh_token": REFRESH, **CLIENT}
        if any(form.get(k) != v for k, v in want.items()):
            return 400, {"error": "invalid_grant", "error_description": "Bad Request"}
        return 200, {"access_token": ACCESS, "expires_in": 3599, "token_type": "Bearer", "scope": SCOPE}

    def get(self, path: str, authorization: str | None) -> tuple[int, dict]:
        parts = urlsplit(path)
        route, query = parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.note("GET", route)
        if authorization != f"Bearer {ACCESS}":
            return error(401, "UNAUTHENTICATED")
        if route == MESSAGES:
            return self.message_list(query)
        if route.startswith(MESSAGES + "/"):
            return self.message(route[len(MESSAGES) + 1:], query)
        if route == EVENTS:
            return self.event_list(query)
        return error(404, "NOT_FOUND")

    def offset(self, query: dict) -> int | None:
        token = query.get("pageToken", "page-0")
        return int(token[5:]) if re.fullmatch(r"page-\d+", token) else None

    def size(self, query: dict) -> int:
        return min(self.page, int(query.get("maxResults", self.page)))

    def message_list(self, query: dict) -> tuple[int, dict]:
        """`messages.list`, newest first; `q` `after:<seconds>` keeps the later messages."""
        offset, size = self.offset(query), self.size(query)
        if offset is None:
            return error(400, "INVALID_ARGUMENT")
        after = re.fullmatch(r"after:(\d+)", query.get("q", ""))
        listed = [m for m in self.messages if after is None or m["internalDate"] > int(after.group(1)) * 1000]
        answer = {"resultSizeEstimate": len(listed)}
        page = [{"id": m["id"], "threadId": m["id"]} for m in listed[offset:offset + size]]
        if page:
            answer["messages"] = page
        if offset + size < len(listed):
            answer["nextPageToken"] = f"page-{offset + size}"
        return 200, answer

    def message(self, mid: str, query: dict) -> tuple[int, dict]:
        """`messages.get` in `format=raw`, or `format=minimal` without the message."""
        found = [m for m in self.messages if m["id"] == mid]
        if not found:
            return error(404, "NOT_FOUND")
        m = found[0]
        answer = {"id": m["id"], "threadId": m["id"], "labelIds": ["INBOX"], "snippet": m["snippet"],
                  "sizeEstimate": len(m["raw"]), "internalDate": str(m["internalDate"])}
        if query.get("format") == "raw":
            answer["raw"] = base64.urlsafe_b64encode(m["raw"]).decode()
        return 200, answer

    def event_list(self, query: dict) -> tuple[int, dict]:
        """`events.list`: the last version of every event for a `timeMin`, of each event changed
        since `syncToken` `sync-<k>` (the first k changes seen); an unknown token answers 410."""
        offset, size = self.offset(query), self.size(query)
        token = query.get("syncToken")
        if offset is None or (token is None) == ("timeMin" not in query):
            return error(400, "INVALID_ARGUMENT")
        seen = 0
        if token is not None:
            k = re.fullmatch(r"sync-(\d+)", token)
            if k is None or int(k.group(1)) > len(self.changes):
                return error(410, "GONE", "fullSyncRequired")
            seen = int(k.group(1))
        listed = latest(self.changes[seen:])
        answer = {"kind": "calendar#events", "items": listed[offset:offset + size]}
        if offset + size < len(listed):
            answer["nextPageToken"] = f"page-{offset + size}"
        else:
            answer["nextSyncToken"] = f"sync-{len(self.changes)}"
        return 200, answer


def error(code: int, status: str, reason: str | None = None) -> tuple[int, dict]:
    body = {"code": code, "message": status, "status": status}
    if reason is not None:
        body["errors"] = [{"domain": "calendar", "reason": reason, "message": status}]
    return code, {"error": body}
