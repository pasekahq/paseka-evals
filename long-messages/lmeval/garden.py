"""Clients of a garden: the paseka garden daemon over its Unix socket, and an in-process lexical
fake over a facts file for smoke runs and tests.

Every client answers ``search(q, k)`` and ``search_batch(qs, k)`` with :class:`Result` objects:
the ranked facts and, when the daemon carries the eval patch (``garden-batch-experiment.patch``),
the best dense cosine of the query (``top_cosine``), which the "garden is empty on this topic"
threshold needs. A stock daemon answers ``/v1/search`` only: no cosine, and a batch becomes a
loop.
"""

from __future__ import annotations

import json
import math
import socket
from dataclasses import dataclass, field

from . import textrules


@dataclass
class Fact:
    fact_id: str
    text: str
    score: float
    source_ref: str = ""


@dataclass
class Result:
    query: str
    facts: list[Fact]
    top_cosine: float | None = None
    timing_us: dict = field(default_factory=dict)


class GardenError(RuntimeError):
    pass


def _post(sock_path: str, method: str, body: dict, timeout: float = 60.0) -> dict:
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        data = json.dumps(body, ensure_ascii=False).encode()
        head = (f"POST /v1/{method} HTTP/1.1\r\nHost: garden\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n")
        s.sendall(head.encode() + data)
        buf = b""
        while chunk := s.recv(1 << 16):
            buf += chunk
    finally:
        s.close()
    head, _, payload = buf.partition(b"\r\n\r\n")
    status = head.split(b" ", 2)[1] if b" " in head else b"?"
    try:
        out = json.loads(payload or b"{}")
    except ValueError as e:
        raise GardenError(f"{method}: bad answer {payload[:200]!r}") from e
    if status != b"200":
        raise GardenError(f"{method}: HTTP {status.decode()} {str(out)[:300]}")
    return out


def _facts(items: list[dict]) -> list[Fact]:
    return [Fact(fact_id=f.get("fact_id", ""), text=f.get("fact", ""), score=float(f.get("score") or 0.0),
                 source_ref=f.get("source_ref") or "") for f in items]


class DaemonGarden:
    """The garden daemon at ``sock``. ``patched`` selects the eval routes (cosine, real batch)."""

    def __init__(self, sock: str, patched: bool = True, private: bool = True):
        self.sock = sock
        self.patched = patched
        self.private = private

    def health(self) -> dict:
        return _post(self.sock, "health", {})

    def search(self, q: str, k: int) -> Result:
        if self.patched:
            a = _post(self.sock, "search_x", {"q": q, "k": k, "private": self.private})
            return Result(q, _facts(a.get("facts", [])), a.get("top_cosine"), a.get("timing_us") or {})
        a = _post(self.sock, "search", {"q": q, "k": k, "private": self.private, "no_miss": True})
        return Result(q, _facts(a.get("facts", [])))

    def search_batch(self, qs: list[str], k: int) -> list[Result]:
        if not self.patched:
            return [self.search(q, k) for q in qs]
        a = _post(self.sock, "search_batch", {"qs": qs, "k": k, "private": self.private})
        return [Result(q, _facts(r.get("facts", [])), r.get("top_cosine"), r.get("timing_us") or {})
                for q, r in zip(qs, a.get("results", []))]


class LexicalFake:
    """BM25 over a facts file (one JSON object per line: ``fact_id``, ``text``), for the synthetic
    example and the tests. ``top_cosine`` is the share of the query's content stems the best fact
    covers, a stand-in with the same role (0..1, higher means closer)."""

    def __init__(self, facts: list[dict]):
        self.ids = [f["fact_id"] for f in facts]
        self.texts = [f["text"] for f in facts]
        self.docs = [[textrules.stem(t) for t in textrules.content_words(x)] for x in self.texts]
        self.df: dict[str, int] = {}
        for d in self.docs:
            for t in set(d):
                self.df[t] = self.df.get(t, 0) + 1
        self.avg = sum(len(d) for d in self.docs) / max(1, len(self.docs))

    @classmethod
    def from_file(cls, path: str) -> "LexicalFake":
        with open(path, encoding="utf-8") as fh:
            return cls([json.loads(line) for line in fh if line.strip()])

    def _score(self, q: list[str], d: list[str]) -> float:
        n = len(self.docs)
        s = 0.0
        for t in set(q):
            tf = d.count(t)
            if not tf:
                continue
            idf = math.log(1 + (n - self.df[t] + 0.5) / (self.df[t] + 0.5))
            s += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(d) / self.avg))
        return s

    def search(self, q: str, k: int) -> Result:
        qs = [textrules.stem(t) for t in textrules.content_words(q)]
        scored = sorted(((self._score(qs, d), i) for i, d in enumerate(self.docs)), key=lambda x: (-x[0], x[1]))
        facts = [Fact(self.ids[i], self.texts[i], s) for s, i in scored[:k] if s > 0]
        cover = 0.0
        if facts and qs:
            best = set(self.docs[scored[0][1]])
            cover = len(set(qs) & best) / len(set(qs))
        return Result(q, facts, cover)

    def search_batch(self, qs: list[str], k: int) -> list[Result]:
        return [self.search(q, k) for q in qs]
