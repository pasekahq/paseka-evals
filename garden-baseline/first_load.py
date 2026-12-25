#!/usr/bin/env python3
"""The first load of a large archive, measured: how much of what matters the night gardener has sent to the model, and
has in the garden, after each budget, and how good its queue's order is (README.md, "First load").

It runs the real `paseka-engine night` over a throwaway stack of baseline.py, night after night on one state, behind a
meter: a gateway of its own on a Unix socket that logs every call with its tokens and the known things its prompt
holds. What the meter does with a call depends on the mode:

  order   no model at all: a label call is answered from recorded labels, an extraction with no facts
  labels  as `order`, but a label call with a group not recorded yet goes to the real gateway and is recorded
  full    every call goes to the real gateway

  first_load.py order --bin BIN --out OUT [--work W] [--night-tokens N]
                                                      the cheap layer whole: the synthetic set, a run per recorded label
                                                      set of firstload/labels-*.json, OUT/run-*.json and OUT/table.md
  first_load.py up --dir D --set SET --bin BIN [--archive A] [--night-tokens N] [--embed-model FILE]
                                                      a fresh stack over SET, or over a copy of A, its built archive
  first_load.py run --dir D --mode order|labels|full [--labels FILE] [--until TOKENS] [--nights N]
                                                      nights until the queue is empty, or a budget or a count ends it
  first_load.py score --dir D [--checkpoints 0.3,1,3] shares per checkpoint, order quality -> order.json, order.md
  first_load.py garden --dir D                        `full`: which things the garden of each checkpoint holds
  first_load.py down --dir D
  first_load.py table A/order.json B/order.json ...   runs of one set side by side, with their spread
  first_load.py records --run-id ID --run-at UTC [--subject-release TAG] [--subject-commit SHA] A/order.json ...
                                                      the runs' means as `paseka-metric` records of the synthetic set

SET is a directory of firstload/build.py (put.jsonl, items.jsonl), or any other in its format. Tokens are the
vendor's: counted by it in `full`, else fitted to it by VENDOR.
"""
import argparse
import base64
import concurrent.futures
import json
import os
import random
import re
import shutil
import socket
import socketserver
import sqlite3
import statistics
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import baseline  # noqa: E402

KINDS = (("You take stock", "label"), ("You sort a personal archive", "extract"), ("You sort the history", "extract"),
         ("You check new facts", "judge"), ("You check whether two entities", "merge"), ("You sort notes", "seedbed"),
         ("You write short summaries", "summary"))
CARD = re.compile(r"^#(\d+) (.+?) \| ", re.M)
UNIT = re.compile(r"^Unit: (.+)$", re.M)
# Groups of agents' working files and coding sessions: what a prompt of them spends without a known thing is
# `service`, any other such prompt `trivia`. A set may name its own in SET/service.json.
SERVICE = ["files:life/work/", "chat:coding"]
CHECKPOINTS = "0.5,1,2,3,5,10,20"
MAX_NIGHTS = 400
SHUFFLES = 200
SOFT = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ "
BUSY_WAIT_S = 60


# What claude-sonnet-5-6 counts for a character of each class of `classes`, fitted on 22 texts of the synthetic set on
# 2026-12-25, each within 3%. The engine's own estimate is 1.0 to 1.7 times too low: least for prose, most for logs.
# The meter bills its own answers by it, as the night's budget is spent in the vendor's tokens.
VENDOR = (0.29, 1.141, 0.536, 0.501)


def classes(text):
    """Characters of a text: ASCII letters and spaces, digits, other ASCII, all other."""
    plain = text.encode("ascii", "ignore")
    letters = sum(plain.count(c) for c in SOFT)
    digits = sum(plain.count(c) for c in b"0123456789")
    return [letters, digits, len(plain) - letters - digits, len(text) - len(plain)]


def counted(text):
    return round(sum(n * w for n, w in zip(classes(text), VENDOR)))


def answer_tokens(unit):
    """Output tokens of a unit's answer with its thinking: ADR-0186 measured a mean of 2,549 and a p95 of 3,466. The
    draw depends on the unit alone."""
    return max(300, random.Random(unit).gauss(2549, 557))


def estimate(text):
    return -(-baseline.weight(text) // 14)


# ---------------------------------------------------------------- the meter

class Meter(socketserver.ThreadingUnixStreamServer):
    """The gateway of the stack: logs each turn to `log`, answers it by the mode."""

    daemon_threads = True

    def __init__(self, path, log, items, mode, labels, upstream=None, night=0, texts="", answers=False):
        if os.path.exists(path):
            os.remove(path)
        self.items = [(a, i["id"]) for i in items for a in i["anchors"]]
        self.escaped = [(json.dumps(a, ensure_ascii=False)[1:-1], i) for a, i in self.items]
        self.labels, self.upstream, self.night, self.n, self.answers = labels, upstream, night, 0, answers
        self.live = {"order": (), "labels": ("label",), "full": tuple(k for _, k in KINDS)}[mode]
        self.log, self.lock, self.unknown = open(log, "a", encoding="utf-8"), threading.Lock(), []
        self.texts = open(texts, "a", encoding="utf-8") if texts else None
        super().__init__(path, Turn)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def stop(self):
        self.shutdown()
        self.server_close()
        self.log.close()
        if self.texts:
            self.texts.close()

    def hits(self, text):
        return sorted({i for (a, i), (e, _) in zip(self.items, self.escaped) if a in text or e in text})

    def describe(self, kind, prompt):
        """What the log keeps of a call: its group and its units with their tokens and known things."""
        if kind == "label":
            return {"groups": len(CARD.findall(prompt))}
        if kind != "extract":
            return {}
        head, _, body = prompt.partition("\n\n")
        got = dict(re.findall(r"^(Source|Group): (.*)$", head, re.M))
        one = UNIT.search(head)
        if one:
            parts = [(one.group(1), body)]
        else:
            cut = UNIT.split(body)
            parts = list(zip(cut[1::2], cut[2::2]))
        if self.texts:
            with self.lock:
                for u, t in parts:
                    self.texts.write(json.dumps({"source": got.get("Source"), "group": got.get("Group"), "unit": u,
                                                 "text": t}, ensure_ascii=False) + "\n")
        return {"source": got.get("Source"), "group": got.get("Group"),
                "units": [{"unit": u, "est": estimate(t), "tokens": counted(t), "hits": self.hits(t)} for u, t in parts]}

    def known(self, prompt):
        """Whether every group of a label call has a recorded label of its card's kind."""
        card = "card" if "\n  > " in prompt else "short"
        return all(card in self.labels.get(key, {}) for _, key in CARD.findall(prompt))

    def canned(self, kind, prompt):
        if kind == "label":
            out = []
            short = "\n  > " not in prompt
            for n, key in CARD.findall(prompt):
                label = self.labels.get(key, {})
                label = label.get("short" if short else "card") or label.get("card") or label.get("short")
                if label:
                    out.append({"g": int(n), **label})
                else:
                    self.unknown.append(key)
            return {"groups": out}
        return {"extract": {"summary": "-", "candidates": []}, "judge": {"items": []}, "merge": {"items": []},
                "seedbed": {"records": []}, "summary": {"people": []}}.get(kind)

    def learn(self, prompt, text):
        """Records the answer of a real label call by group key and card."""
        try:
            groups = json.loads(text[text.index("{"):text.rindex("}") + 1])["groups"]
        except (ValueError, KeyError):
            return
        keys, kind = dict(CARD.findall(prompt)), "card" if "\n  > " in prompt else "short"
        with self.lock:
            for g in groups:
                key = keys.get(str(g.get("g")))
                if key and all(isinstance(g.get(k), int) for k in ("personal", "primary", "owner", "lasting")):
                    self.labels.setdefault(key, {})[kind] = {k: g.get(k) for k in (
                        "what", "kind", "personal", "primary", "owner", "lasting")}

    def write(self, row):
        with self.lock:
            self.log.write(json.dumps(row, ensure_ascii=False) + "\n")
            self.log.flush()


class Turn(socketserver.StreamRequestHandler):
    server: Meter

    def handle(self):
        try:
            self.turn()
        except BrokenPipeError:
            pass  # the engine hangs up at the `stop` event

    def turn(self):
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            line = self.rfile.readline()
            if not line:
                return
            head += line
        size = next((int(h.split(b":")[1]) for h in head.split(b"\r\n") if h.lower().startswith(b"content-length")), 0)
        raw = self.rfile.read(size)
        s = self.server
        if not head.startswith(b"POST /v1/model/turn"):
            # the engine's questions about routes and limits: the real gateway's, or none
            return self.forward(head, raw) if s.upstream and s.live else self.reply(404, {"class": "bad_request",
                                                                                "retryable": False, "message": "meter"})
        body = json.loads(raw)
        system, prompt = body["system"], body["messages"][0]["content"][0]["text"]
        kind = next((k for start, k in KINDS if system.startswith(start)), None)
        with s.lock:
            s.n += 1
            n = s.n
        row = {"night": s.night, "n": n, "at": round(time.time(), 1), "kind": kind,
               "est": estimate(system) + estimate(prompt), **s.describe(kind, prompt)}
        row["tokens"] = counted(system + prompt)
        if kind in s.live and not (s.live == ("label",) and s.known(prompt)):
            events = self.forward(head, raw)
            text = "".join(e.get("text", "") for e in events if e.get("type") == "text_delta")
            usage = [e["usage"] for e in events if e.get("type") == "usage"]
            stop = next((e for e in events if e.get("type") == "stop"), {})
            if kind == "label":
                s.learn(prompt, text)
            s.write({**row, "usage": usage[-1] if usage else None, "stop": stop.get("reason"), "model": stop.get("model")})
            return None
        answer = s.canned(kind, prompt)
        if answer is None:
            return self.reply(400, {"class": "bad_request", "retryable": False, "message": "meter: unknown prompt"})
        reason = "end"
        if s.answers and kind == "extract" and sum(answer_tokens(u["unit"]) for u in row["units"]) > body["max_tokens"]:
            row["stop"] = reason = "max_tokens"
        s.write(row)
        text = json.dumps(answer, ensure_ascii=False)
        self.stream([{"type": "route", "route": {"vendor": "stub", "model": "stub", "login_label": "stub", "lease": "stub"}},
                     {"type": "text_delta", "text": text},
                     {"type": "usage", "usage": {"input": row["tokens"], "output": estimate(text), "cache_read": 0, "cache_write": 0}},
                     {"type": "stop", "reason": reason}])
        return None

    def reply(self, status, obj):
        data = json.dumps(obj).encode()
        self.wfile.write(b"HTTP/1.1 %d X\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s"
                         % (status, len(data), data))

    def stream(self, events):
        self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\nTransfer-Encoding: chunked\r\n"
                         b"Connection: close\r\n\r\n")
        for event in events:
            line = json.dumps(event, ensure_ascii=False).encode() + b"\n"
            self.wfile.write(b"%x\r\n%s\r\n" % (len(line), line))
        self.wfile.write(b"0\r\n\r\n")

    def forward(self, head, raw):
        """Passes the request to the real gateway and its answer back byte for byte; the answer's events."""
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        up.settimeout(900)
        got = b""
        try:
            up.connect(self.server.upstream)
            lines = [h for h in head.split(b"\r\n") if h and not h.lower().startswith(b"connection:")]
            up.sendall(b"\r\n".join(lines) + b"\r\nConnection: close\r\n\r\n" + raw)
            while True:
                data = up.recv(65536)
                if not data:
                    break
                got += data
                self.wfile.write(data)
        except OSError:
            pass  # the engine sees a cut stream and decides itself
        finally:
            up.close()
        events = []
        for line in got.split(b"\n"):
            if line.startswith(b"{"):
                try:
                    events.append(json.loads(line))
                except ValueError:
                    pass
        return events


# ---------------------------------------------------------------- the stack

def copy_db(path, dest):
    src, dst = sqlite3.connect(f"file:{os.path.abspath(path)}?mode=ro", uri=True), sqlite3.connect(dest)
    src.backup(dst)
    dst.close()
    src.close()


def cmd_up(a):
    d = os.path.abspath(a.dir)
    os.makedirs(d, exist_ok=True)
    archive, run = os.path.join(d, "memory.archive"), baseline.rdir(d)
    if a.archive and not os.path.exists(archive):
        copy_db(a.archive, archive)
    fresh = not os.path.exists(archive)
    if fresh:
        # `config` wants an archive with entries, which the memory daemon makes at the first put
        db = sqlite3.connect(archive)
        db.execute("CREATE TABLE entries (x)")
        db.execute("INSERT INTO entries VALUES (1)")
        db.commit()
        db.close()
    baseline.cmd_config(argparse.Namespace(
        dir=d, archive=archive, bin=os.path.abspath(a.bin), gateway=os.path.join(run, "meter.sock"), sources="*",
        roles="user,assistant", separator="/", message_chars=a.message_chars, route=a.route,
        budget_tokens=a.night_tokens, judge_share=a.judge_share, embed_model=a.embed_model, ort=""))
    if fresh:
        os.remove(archive)
    baseline.write_json(os.path.join(d, "first-load.json"), {
        "set": os.path.abspath(a.set), "gateway": a.gateway, "night_tokens": a.night_tokens,
        "stage_c_tokens": round(a.night_tokens * (1 - a.judge_share)), "message_chars": a.message_chars})
    up = baseline.cmd_up(argparse.Namespace(dir=d))
    n = put(os.path.join(run, "memory.sock"), os.path.join(a.set, "put.jsonl")) if fresh else 0
    return {"put": n, "health": (up["health"] or {}).get("dense")}


def put(sock, path, width=4):
    """Every entry of `path` into the archive, in the file's order within a source."""
    def one(line):
        it = json.loads(line)
        req = {k: it[k] for k in ("source", "external_id", "kind", "text")}
        req["bytes_b64"] = base64.b64encode(it["text"].encode()).decode()
        for k in ("who", "at"):
            if it.get(k) is not None:
                req[k] = it[k]
        baseline.post(sock, "put", req)
    with open(path, encoding="utf-8") as f, concurrent.futures.ThreadPoolExecutor(width) as pool:
        n = 0
        while True:
            batch = [x for _, x in zip(range(2000), f)]
            if not batch:
                return n
            n += len(list(pool.map(one, batch)))


def load_labels(path):
    return baseline.read_json(path) if path and os.path.exists(path) else {}


def cmd_run(a):
    d = os.path.abspath(a.dir)
    cfg, run = baseline.read_json(os.path.join(d, "first-load.json")), baseline.rdir(d)
    items = baseline.read_jsonl(os.path.join(cfg["set"], "items.jsonl"))
    log = os.path.join(d, "calls-first-load.jsonl")
    before = baseline.read_jsonl(log) if os.path.exists(log) else []
    labels = load_labels(a.labels)
    if a.mode == "order" and not labels:
        sys.exit("--mode order needs --labels FILE, recorded by --mode labels")
    night, spent = max((r["night"] for r in before), default=0), stage_c(before)
    meter = Meter(os.path.join(run, "meter.sock"), log, items, a.mode, labels, cfg["gateway"], night,
                  a.texts, a.answers)
    runs = []
    try:
        while len(runs) < a.nights:
            meter.night = night = night + 1
            had = meter.n
            out = baseline.cmd_night(argparse.Namespace(dir=d))
            queue = baseline.read_json(os.path.join(d, "night", "queue.json"))
            spent = stage_c(baseline.read_jsonl(log))
            total = (baseline.night_lines(d) or [{}])[-1]
            runs.append({"night": night, "exit": out["exit"], "seconds": out["seconds"], "stage_c_tokens": spent,
                         "units": queue["units"], "units_done": queue["units_done"], "stop": total.get("stop"),
                         "error": total.get("error")})
            print(json.dumps(runs[-1]), file=sys.stderr, flush=True)
            if out["exit"] and a.mode == "full" and "gateway" in (total.get("error") or ""):
                time.sleep(BUSY_WAIT_S)  # the gateway ended the night: the next one goes on from the queue
                continue
            if a.mode == "full":
                snapshot(d, night, spent)
            if out["exit"] or meter.n == had or total.get("stop") == "done" or spent >= a.until * 1e6:
                break
    finally:
        meter.stop()
        if a.mode != "order" and a.labels:
            baseline.write_json(a.labels, dict(sorted(meter.labels.items())))
    if meter.unknown:
        print(f"groups without a recorded label: {len(set(meter.unknown))}", file=sys.stderr)
    baseline.write_json(os.path.join(d, "nights.json"), runs)
    return {"nights": len(runs), "last": runs[-1], "groups_without_label": len(set(meter.unknown))}


def snapshot(d, night, spent):
    """The garden after a night, as a file of its own."""
    out = os.path.join(d, "checkpoints")
    os.makedirs(out, exist_ok=True)
    copy_db(os.path.join(d, "garden.sqlite3"), os.path.join(out, f"{night:03d}-{spent}.sqlite3"))


# ---------------------------------------------------------------- the score

def cost(row):
    """Input tokens of a call: the vendor's count, else the meter's of a canned answer."""
    u = row.get("usage")
    return sum(u.get(k) or 0 for k in ("input", "cache_read", "cache_write")) if u else row["tokens"]


def stage_c(rows):
    return sum(cost(r) for r in rows if r["kind"] in ("label", "extract"))


def service_of(cfg_set):
    path = os.path.join(cfg_set, "service.json")
    return tuple(baseline.read_json(path)) if os.path.exists(path) else tuple(SERVICE)


def steps_of(rows, service, known):
    """The calls of stage c in order: cost, class, and the known things first sent by each. A call's cost is
    split over its units by their size."""
    out = []
    for r in rows:
        if r["kind"] == "label":
            out.append({"cost": cost(r), "parts": [("labels", cost(r), [])]})
        elif r["kind"] == "extract":
            total, parts = sum(u.get("tokens", u["est"]) for u in r["units"]) or 1, []
            for u in r["units"]:
                hits = [h for h in u["hits"] if h in known and r.get("stop") != "max_tokens"]  # a cut answer is lost
                klass = "important" if hits else "service" if (r["group"] or "").startswith(service) else "trivia"
                parts.append((klass, cost(r) * u.get("tokens", u["est"]) / total, hits))
            out.append({"cost": cost(r), "parts": parts, "group": r["group"]})
    return out


def curve(steps):
    """[(spent after the call, things newly sent)], the labels included in the spend."""
    spent, seen, out = 0, set(), []
    for s in steps:
        spent += s["cost"]
        new = {h for _, _, hits in s["parts"] for h in hits} - seen
        seen |= new
        out.append((spent, new))
    return out


def area(steps, n, horizon=None):
    """The mean share of the `n` things sent over the spend from 0 to `horizon` (the whole queue by default)."""
    points = curve(steps)
    end = horizon or points[-1][0]
    return sum(len(new) * max(0, end - at) for at, new in points) / (n * end) if n and end else 0.0


def ideal(steps):
    """The calls without the labels, the most new things per token first."""
    left = [s for s in steps if s["parts"][0][0] != "labels"]
    rich = [(s, {h for _, _, hits in s["parts"] for h in hits}) for s in left]
    poor, rich = [s for s, h in rich if not h], [(s, h) for s, h in rich if h]
    seen, out = set(), []
    while rich:
        k = max(range(len(rich)), key=lambda i: (len(rich[i][1] - seen) / rich[i][0]["cost"], -i))
        s, h = rich.pop(k)
        seen |= h
        out.append(s)
    return out + poor


def reach(steps, n, share):
    """The spend at which `share` of the `n` things is sent, None when it never is."""
    got = 0
    for at, new in curve(steps):
        got += len(new)
        if n and got >= share * n:
            return at
    return None


def score(rows, items, service, checkpoints, seed=1, drained=True):
    known = {i["id"]: i for i in items if i["level"] != "minor"}
    top = {k for k, i in known.items() if i["level"] == "top"}
    steps = steps_of(rows, service, known)
    cats = sorted({i["category"] for i in known.values()})
    total = sum(s["cost"] for s in steps)
    out = {"stage_c_tokens": total, "calls": len(steps), "important": len(known), "top": len(top), "checkpoints": []}
    marks, done = sorted(c * 1e6 for c in checkpoints), 0
    marks = [m for m in marks if m < total] + [total]
    spent, seen, by = 0, set(), dict.fromkeys(("labels", "important", "trivia", "service"), 0.0)
    k = 0
    for mark in marks:
        while k < len(steps) and spent + steps[k]["cost"] <= mark:
            spent += steps[k]["cost"]
            for klass, c, hits in steps[k]["parts"]:
                by[klass] += c
                seen |= set(hits)
            k += 1
        out["checkpoints"].append({
            "tokens": round(mark), "spent": spent, "sent": round(len(seen) / max(1, len(known)), 4),
            "sent_top": round(len(seen & top) / len(top), 4) if top else None,
            "spend": {c: round(v / max(1, spent), 4) for c, v in by.items()},
            "by_category": {c: round(sum(known[h]["category"] == c for h in seen)
                                     / sum(i["category"] == c for i in known.values()), 4) for c in cats}})
        done = len(seen)
    out["never_sent"] = sorted(set(known) - seen)
    out["drained"] = drained
    best = ideal(steps)
    d = random.Random(seed)
    calls = [s for s in steps if s["parts"][0][0] != "labels"]
    shuffles = [d.sample(calls, len(calls)) for _ in range(SHUFFLES)]
    out["reach"] = {str(p): {"queue": reach(steps, len(known), p), "queue_top": reach([
        {**s, "parts": [(c, v, [h for h in hits if h in top]) for c, v, hits in s["parts"]]} for s in steps], len(top), p),
        "ideal": reach(best, len(known), p),
        "random": median([reach(s, len(known), p) for s in shuffles])} for p in (0.5, 0.8, 0.95)}
    out["order"] = {}
    for name, horizon in (("whole", None), ("first_tenth", total / 10)):
        q, i, r = area(steps, done, horizon), area(best, done, horizon), statistics.fmean(area(s, done, horizon) for s in shuffles)
        out["order"][name] = {"queue": round(q, 4), "ideal": round(i, 4), "random": round(r, 4),
                              "quality": round((q - r) / (i - r), 4) if i > r else None}
    out["what_if"] = what_if(steps, known, marks)
    return out


def median(values):
    values = [v for v in values if v is not None]
    return round(statistics.median(values)) if values else None


def what_if(steps, known, marks):
    """The same calls in another order, no new run: bounds on what a change of the queue may win."""
    def service(s):
        return all(p[0] == "service" for p in s["parts"])
    label = [s for s in steps if s["parts"][0][0] == "labels"]
    calls = [s for s in steps if s["parts"][0][0] != "labels"]
    groups = {}
    for s in calls:
        groups.setdefault(s.get("group"), []).append(s)
    inside = {g: iter(ideal(ss)) for g, ss in groups.items()}
    whole = ideal([{"cost": sum(s["cost"] for s in ss), "parts": [p for s in ss for p in s["parts"]], "group": g}
                   for g, ss in groups.items()])
    variants = {
        "each group's best calls first": [s if s["parts"][0][0] == "labels" else next(inside[s.get("group")]) for s in steps],
        "best groups first": label[:1] + [s for g in whole for s in groups[g["group"]]],
        "service files last": [s for s in steps if not service(s)] + [s for s in steps if service(s)],
        "labels free": calls,
        "smallest calls first": label[:1] + sorted(calls, key=lambda s: s["cost"]),
    }
    out = {}
    for name, order in variants.items():
        points = curve(order)
        out[name] = {"sent": [round(sum(len(new) for at, new in points if at <= m) / max(1, len(known)), 4) for m in marks],
                     "reach": {str(p): reach(order, len(known), p) for p in (0.5, 0.8, 0.95)}}
    return out


def millions(n):
    return "never" if n is None else f"{n / 1e6:.2f}M"


def cmd_score(a):
    d = os.path.abspath(a.dir)
    cfg = baseline.read_json(os.path.join(d, "first-load.json"))
    items = baseline.read_jsonl(os.path.join(cfg["set"], "items.jsonl"))
    rows = baseline.read_jsonl(os.path.join(d, "calls-first-load.jsonl"))
    out = score(rows, items, service_of(cfg["set"]), [float(x) for x in a.checkpoints.split(",")],
                drained=all(n["units_done"] == n["units"] for n in baseline.read_json(os.path.join(d, "nights.json"))[-1:]))
    out["night_tokens"], out["nights"] = cfg["stage_c_tokens"], max(r["night"] for r in rows)
    billed = [r for r in rows if r.get("usage") and r["kind"] in ("label", "extract")]
    if billed:
        out["tokens_per_estimate"] = round(sum(cost(r) for r in billed) / sum(r["est"] for r in billed), 4)
        out["models"] = sorted({r["model"] for r in billed if r.get("model")})
    garden = os.path.join(d, "garden-first-load.json")
    if os.path.exists(garden):
        out["garden"] = baseline.read_json(garden)
    baseline.write_json(os.path.join(d, "order.json"), out)
    with open(os.path.join(d, "order.md"), "w", encoding="utf-8") as f:
        f.write(markdown([out]))
    return {k: out[k] for k in ("stage_c_tokens", "calls", "nights", "reach", "order")}


def spread(values, form):
    values = [v for v in values if v is not None]
    if not values:
        return "never"
    lo, hi = form(min(values)), form(max(values))
    mid = form(statistics.fmean(values))
    return mid if lo == hi else f"{mid} ({lo} to {hi})"


def percent(v):
    return f"{100 * v:.0f}%"


def markdown(runs):
    """One table per question over runs of one set: the mean, with the least and the most when they differ."""
    marks = [c["tokens"] for c in runs[0]["checkpoints"]]
    marks = [m for m in marks[:-1] if all(any(c["tokens"] == m for c in r["checkpoints"][:-1]) for r in runs)]
    at = [[next(c for c in r["checkpoints"] if c["tokens"] == m) for r in runs] for m in marks] + [[r["checkpoints"][-1] for r in runs]]
    drained = all(r.get("drained", True) for r in runs)
    names = [millions(m) for m in marks] + ["whole queue" if drained else "at the end"]
    out = [f"Runs: {len(runs)}; stage c per night {millions(runs[0].get('night_tokens'))}; {'whole queue' if drained else 'stopped at'} "
           f"{spread([r['stage_c_tokens'] for r in runs], millions)}; important things {runs[0]['important']}, top {runs[0]['top']}.", "",
           "| Spent | Important sent | Top sent | On important | On service files | On trivia | On labels |",
           "|---|---|---|---|---|---|---|"]
    for name, cs in zip(names, at):
        cells = [spread([c["sent"] for c in cs], percent), spread([c["sent_top"] for c in cs], percent) if runs[0]["top"] else "-"]
        cells += [spread([c["spend"][k] for c in cs], percent) for k in ("important", "service", "trivia", "labels")]
        out.append(f"| {name} | " + " | ".join(cells) + " |")
    cats = sorted(runs[0]["checkpoints"][0]["by_category"])
    out += ["", "| Sent by category | " + " | ".join(cats) + " |", "|---" * (len(cats) + 1) + "|"]
    for name, cs in zip(names, at):
        out.append(f"| {name} | " + " | ".join(spread([c["by_category"][k] for c in cs], percent) for k in cats) + " |")
    if not drained:
        return "\n".join(out + garden_table(runs)) + "\n"  # a queue cut short has no order to judge
    out += ["", "| Budget for | queue | queue, top | ideal order | random order |", "|---|---|---|---|---|"]
    for p in ("0.5", "0.8", "0.95"):
        out.append(f"| {percent(float(p))} of the important | " + " | ".join(
            "-" if k == "queue_top" and not runs[0]["top"] else spread([r["reach"][p][k] for r in runs], millions)
            for k in ("queue", "queue_top", "ideal", "random")) + " |")
    out += ["", "| Order quality (0 random, 1 ideal) | |", "|---|---|"]
    for k in ("whole", "first_tenth"):
        out.append(f"| {k.replace('_', ' ')} | {spread([r['order'][k]['quality'] for r in runs], lambda v: f'{v:.2f}')} |")
    out += ["", "| Same calls reordered | " + " | ".join(names) + " | 80% at |", "|---" * (len(names) + 2) + "|"]
    for v in runs[0]["what_if"]:
        cells = []
        for m in marks + [None]:
            shares = []
            for r in runs:
                k = -1 if m is None else [c["tokens"] for c in r["checkpoints"]].index(m)
                shares.append(r["what_if"][v]["sent"][k])
            cells.append(spread(shares, percent))
        out.append(f"| {v} | " + " | ".join(cells) + " | " + spread([r["what_if"][v]["reach"]["0.8"] for r in runs], millions) + " |")
    return "\n".join(out + garden_table(runs)) + "\n"


def garden_table(runs):
    if not all("garden" in r for r in runs):
        return []
    out = ["", "| Garden after | Important sent | Important in the garden | Top in the garden | Facts |", "|---|---|---|---|---|"]
    for cs in zip(*(r["garden"]["checkpoints"] for r in runs)):
        out.append(f"| {spread([c['spent'] for c in cs], millions)} | {spread([c['sent'] for c in cs], percent)} | "
                   f"{spread([c['held'] for c in cs], percent)} | {spread([c['held_top'] for c in cs], percent)} | "
                   f"{spread([c['facts'] for c in cs], lambda v: f'{v:.0f}')} |")
    return out


# ---------------------------------------------------------------- the garden's side

HELD_SYSTEM = """You check what a personal assistant's memory holds. The input gives numbered things that are true of the
owner, Марина Ковалёва, each with the memory's facts that may state it. A thing is held when its facts, taken together,
state its main point; a missing detail (an exact day, a sum of second importance, a middle name) does not matter, a missing
or different main point does. Judge by the facts given alone. Answer with JSON alone:
{"things": [{"n": 1, "held": true, "facts": [2]}]}"""
STEM = re.compile(r"\w{4,}|\d+")


def stems(text):
    return {w[:5] for w in STEM.findall(text.lower())}


def near(thing, facts, k=8):
    """The facts sharing the most telling word stems with the thing."""
    want = stems(thing)
    count = {}
    for f in facts:
        for w in f["stems"] & want:
            count[w] = count.get(w, 0) + 1
    ranked = sorted(facts, key=lambda f: -sum(1 / count[w] for w in f["stems"] & want))
    return [f for f in ranked[:k] if f["stems"] & want]


def cmd_garden(a):
    """The things each checkpoint's garden holds: only those a call has sent by then are asked about."""
    d = os.path.abspath(a.dir)
    cfg = baseline.read_json(os.path.join(d, "first-load.json"))
    items = {i["id"]: i for i in baseline.read_jsonl(os.path.join(cfg["set"], "items.jsonl")) if i["level"] != "minor"}
    rows = baseline.read_jsonl(os.path.join(d, "calls-first-load.jsonl"))
    out, verdicts = {"checkpoints": []}, {}
    for name in sorted(os.listdir(os.path.join(d, "checkpoints"))):
        if not name.endswith(".sqlite3"):
            continue
        night, spent = int(name[:3]), int(name[4:-8])
        facts = [{**f, "stems": stems(f"{f['entity']} {f['fact']}")}
                 for f in baseline.live_facts(os.path.join(d, "checkpoints", name))]
        sent = sorted({h for r in rows if r["night"] <= night for u in r.get("units", []) for h in u["hits"] if h in items})
        ask = [(i, near(items[i]["fact"], facts)) for i in sent]
        ask = [(i, fs) for i, fs in ask if fs]
        held = set()
        for at in range(0, len(ask), 12):
            batch, text = ask[at:at + 12], []
            for n, (i, fs) in enumerate(batch, 1):
                text.append(f"{n}. {items[i]['fact']}")
                text += [f"   {k}) {f['entity']}: {f['fact']}" for k, f in enumerate(fs, 1)]
            answer = baseline.parse_json(baseline.call_model(a, d, "judge-held", HELD_SYSTEM, "\n".join(text), a.judge_model, 3000))
            held |= {batch[x["n"] - 1][0] for x in answer["things"] if x.get("held") and 0 < x.get("n", 0) <= len(batch)}
        top = [i for i, x in items.items() if x["level"] == "top"]
        cats = sorted({x["category"] for x in items.values()})
        verdicts[name] = {"sent": sent, "held": sorted(held)}
        out["checkpoints"].append({
            "night": night, "spent": spent, "facts": len(facts), "sent": round(len(sent) / len(items), 4),
            "held": round(len(held) / len(items), 4), "held_top": round(len(held & set(top)) / max(1, len(top)), 4),
            "held_of_sent": round(len(held) / max(1, len(sent)), 4),
            "by_category": {c: round(sum(items[i]["category"] == c for i in held)
                                     / sum(x["category"] == c for x in items.values()), 4) for c in cats}})
    baseline.write_json(os.path.join(d, "garden-first-load.json"), out)
    baseline.write_json(os.path.join(d, "garden-verdicts.json"), verdicts)
    return out


def cmd_order(a):
    """The cheap layer in one command; the label sets are the spread."""
    out, home = os.path.abspath(a.out), os.path.join(os.path.dirname(os.path.abspath(__file__)), "firstload")
    os.makedirs(out, exist_ok=True)
    work = tempfile.mkdtemp(prefix="first-load-", dir=a.work or None)
    sets = sorted(x for x in os.listdir(home) if re.fullmatch(r"labels-\d+\.json", x))
    reports, archive = [], ""
    try:
        data = a.set
        if not data:
            sys.path.insert(0, home)
            import build
            data = os.path.join(work, "set")
            build.write(data)
        for n, name in enumerate(a.labels or [os.path.join(home, x) for x in sets], 1):
            d = os.path.join(work, f"run-{n}")
            args = ["--dir", d]
            main(["up", *args, "--set", data, "--bin", a.bin, "--night-tokens", str(a.night_tokens), "--archive", archive])
            try:
                if not archive:
                    archive = os.path.join(work, "built.archive")
                    copy_db(os.path.join(d, "memory.archive"), archive)
                main(["run", *args, "--mode", "order", "--labels", name])
                main(["score", *args, "--checkpoints", a.checkpoints])
            finally:
                main(["down", *args])
            reports.append(os.path.join(out, f"run-{n}.json"))
            shutil.copy(os.path.join(d, "order.json"), reports[-1])
            shutil.rmtree(d)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    text = markdown([baseline.read_json(p) for p in reports])
    baseline.write_text(os.path.join(out, "table.md"), text)
    print(text)


def cmd_down(a):
    d = os.path.abspath(a.dir)
    out = baseline.cmd_down(a)
    shutil.rmtree(baseline.rdir(d), ignore_errors=True)
    return out


def cmd_table(a):
    text = markdown([baseline.read_json(p) for p in a.reports])
    print(text, end="")


def mean(values):
    return round(statistics.fmean(values), 6) if values and None not in values else None


def build_records(runs, run, subject, dataset):
    """The means over runs of the synthetic set: `@<k>` of a share is k million tokens spent, of a budget k percent
    of the important things. A budget some run never reached has no record."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))
    from evals import records
    full = all("garden" in r for r in runs)
    seen = {m for r in runs for m in r.get("models", [])}
    models = {"night": seen.pop()} if full and len(seen) == 1 else {}
    sub, scorer = ("first-load.garden", "important-held") if full else ("first-load.order", "important-sent")
    out = []

    def add(metric, value, unit, **slice_):
        if value is None:
            return
        rec = records.record(f"gardener.{metric}", value, unit=unit, n=runs[0]["important"], dataset=dataset,
                             stage="night", run=run, producer={"name": "paseka-evals garden-baseline/first_load.py", "commit": None},
                             slice_=slice_, setting={"night_tokens": runs[0]["night_tokens"]}, subject=subject,
                             models=models,
                             input_snapshot=f"first-load-{dataset['sha256'][:12]}")
        rec.update(version=records.V11, eval="first-load", subeval=sub, n_total=runs[0]["important"], epochs=len(runs),
                   scorer={"id": scorer, "version": "1"})
        out.append(rec)

    if full:
        for cs in zip(*(r["garden"]["checkpoints"] for r in runs)):
            k = round(statistics.fmean(c["spent"] for c in cs) / 1e6)
            if k:
                add(f"important_sent_share@{k}", mean([c["sent"] for c in cs]), "share")
                add(f"important_held_share@{k}", mean([c["held"] for c in cs]), "share")
                add(f"important_held_share@{k}", mean([c["held_top"] for c in cs]), "share", level="top")
    else:
        for c in runs[0]["checkpoints"][:-1]:
            if c["tokens"] % 1_000_000:
                continue
            k, cs = c["tokens"] // 1_000_000, [next(x for x in r["checkpoints"] if x["tokens"] == c["tokens"]) for r in runs]
            add(f"important_sent_share@{k}", mean([x["sent"] for x in cs]), "share")
            add(f"important_sent_share@{k}", mean([x["sent_top"] for x in cs]), "share", level="top")
            add(f"waste_share@{k}", mean([x["spend"]["service"] + x["spend"]["trivia"] for x in cs]), "share")
        for p in ("0.5", "0.8", "0.95"):
            for name, slice_ in (("queue", {}), ("queue_top", {"level": "top"})):
                add(f"tokens_to_important@{round(100 * float(p))}", mean([r["reach"][p][name] for r in runs]), "tokens", **slice_)
        add("queue_order_quality", mean([max(0, r["order"]["whole"]["quality"]) for r in runs]), "share")
    registry = records.load_registry()
    errors = [e for r in out for e in records.validate(r, registry)]
    if errors:
        sys.exit(f"records: {errors[0]}")
    return records.dumps(out)


def cmd_records(a):
    manifest = baseline.read_json(os.path.join(os.path.dirname(os.path.abspath(__file__)), "firstload", "manifest.json"))
    runs = [baseline.read_json(p) for p in a.reports]
    if any(r["important"] != manifest["important"] for r in runs):
        sys.exit("records are of the synthetic set only")
    print(build_records(
        runs, {"id": a.run_id, "at": a.run_at, "class": "model-stage" if "garden" in runs[0] else "replay",
               "source": a.run_source, "url": a.run_url},
        {"release": a.subject_release, "commit": a.subject_commit},
        {"id": "paseka-synthetic-first-load", "sha256": manifest["sha256"]["put.jsonl"], "subset": None, "origin": "synthetic"}), end="")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def cmd(name, fn):
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
        if name not in ("table", "order", "records"):
            s.add_argument("--dir", required=True)
        return s
    s = cmd("order", cmd_order)
    s.add_argument("--bin", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--work", default="", help="where the throwaway stacks live; a tmpfs is many times faster")
    s.add_argument("--set", default="", help="another set than the synthetic one")
    s.add_argument("--labels", action="append", help="a label set, repeatable; default firstload/labels-*.json")
    s.add_argument("--night-tokens", type=int, default=1_200_000)
    s.add_argument("--checkpoints", default=CHECKPOINTS)
    s = cmd("up", cmd_up)
    s.add_argument("--set", required=True)
    s.add_argument("--bin", required=True)
    s.add_argument("--archive", default="", help="a memory.archive an earlier `up` of the same set built")
    s.add_argument("--gateway", default="/run/user/%d/qb-gateway/gateway.sock" % os.getuid())
    s.add_argument("--night-tokens", type=int, default=1_200_000)
    s.add_argument("--judge-share", type=float, default=1 / 6)
    s.add_argument("--message-chars", type=int, default=3000)
    s.add_argument("--route", default="small")
    s.add_argument("--embed-model", default="")
    s = cmd("run", cmd_run)
    s.add_argument("--mode", choices=("order", "labels", "full"), required=True)
    s.add_argument("--labels", default="")
    s.add_argument("--answers", action="store_true", help="`order`: a call whose units' answers would pass the "
                   "night's max_tokens stops there, as a real one does")
    s.add_argument("--texts", default="", help="keep the text of every unit sent, for priority.py")
    s.add_argument("--until", type=float, default=float("inf"), help="millions of stage c tokens")
    s.add_argument("--nights", type=int, default=MAX_NIGHTS)
    s = cmd("score", cmd_score)
    s.add_argument("--checkpoints", default=CHECKPOINTS)
    s = cmd("garden", cmd_garden)
    s.add_argument("--api", default=os.environ.get("BASELINE_API", baseline.API))
    s.add_argument("--allow-remote-api", action="store_true")
    s.add_argument("--token-file", default=os.environ.get("BASELINE_TOKEN_FILE",
                                                          "~/.config/paseka/secrets/hive-gateway.token"))
    s.add_argument("--judge-model", default=baseline.JUDGE_MODEL)
    cmd("down", cmd_down)
    s = cmd("table", cmd_table)
    s.add_argument("reports", nargs="+")
    s = cmd("records", cmd_records)
    s.add_argument("--run-id", required=True)
    s.add_argument("--run-at", required=True)
    for name in ("--run-source", "--run-url", "--subject-release", "--subject-commit"):
        s.add_argument(name)
    s.add_argument("reports", nargs="+")
    a = ap.parse_args(argv)
    out = a.fn(a)
    if out is not None:
        print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
