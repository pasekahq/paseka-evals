#!/usr/bin/env python3
"""Baseline of the night gardener on one archive: a fresh Paseka stack (archive copy, empty garden),
one night under a budget of input tokens, and four measures of what it grew (garden-baseline/README.md).

Stdlib only; runs under `python3 -I` on any host that has the four Paseka binaries and a qb gateway.
Every file it writes stays in the stack directory `--dir` (owner data never enters this repository).

  baseline.py config --dir D --archive A --bin B --gateway SOCK --sources s1,s2 [--budget-tokens N]
  baseline.py up --dir D | down --dir D
  baseline.py night --dir D                    one run of `paseka-engine night`
  baseline.py coverage --dir D [--archive-total]
                                               tokens of the archive sent / screened / not reached
  baseline.py facts --dir D [--n 30 --seed S]  random live facts of the garden -> facts-sample.jsonl
  baseline.py judge-facts --dir D              junk share of the sample (model judge with examples)
  baseline.py gold-gen --dir D --docs DOCS.jsonl [--per-doc 3]  candidate gold questions
  baseline.py gold-pick --dir D [--n 30]       30 balanced questions out of the candidates -> gold.jsonl
  baseline.py gold-eval --dir D [--gold G --k 10]  garden search per question, judged against the answer
  baseline.py report --dir D [--label L]       report.json + report.md

The model calls (judges, gold) go to an Anthropic Messages front (`--api`, default the qb gateway's
loopback front) with the bearer in `--token-file`; each call's usage is appended to D/calls.jsonl.
"""
import argparse
import base64
import hashlib
import http.client
import json
import math
import os
import random
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

API = "http://127.0.0.1:18790/v1/messages"
JUDGE_MODEL = "claude-sonnet-5-5"
GOLD_MODEL = "claude-opus-5-5"
# USD per million tokens (Anthropic list prices; cache write = 1.25 x input), for the $ column only.
PRICES = {
    "claude-sonnet-5-5": {"input": 2.0, "output": 10.0, "cache_read": 0.10, "cache_write": 2.5},
    "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.20, "cache_write": 5.0},
}
NIGHT_MODEL = "claude-sonnet-5-5"  # route `small` of the stock qb role (difficulty 0)
JUNK_CLASSES = ("ok", "junk")
GOLD_CLASSES = ("yes", "partial", "no")
# The garden refuses an empty ort_library; its native embedder (model.paseka-infer) never opens it.
NO_ORT = "/nonexistent-ort"


# ---------------------------------------------------------------- the engine's token estimate

def weight_sql(expr, cap=None):
    """SQL for the engine's prompt weight of a text (night/spend.rs: 4 per ASCII char, 7 per other),
    from its characters and UTF-8 bytes; a non-ASCII char is counted as two bytes (Cyrillic)."""
    chars, nbytes = f"length({expr})", f"length(CAST({expr} AS BLOB))"
    w = f"(4 * {chars} + 3 * ({nbytes} - {chars}))"
    if cap is None:
        return w
    # Cut to `cap` characters: the weight scales with the kept share of the characters.
    return f"(CASE WHEN {chars} > {cap} THEN {w} * {cap} * 1.0 / {chars} ELSE {w} END)"


def est_tokens(weight):
    return int(-(-weight // 14))


def weight(text):
    return sum(4 if ord(c) < 128 else 7 for c in text)


# ---------------------------------------------------------------- stack

def rdir(d):
    """The stack's socket directory (a short path: a socket path has at most 107 bytes)."""
    run = os.environ.get("BASELINE_RUN") or "/run/user/%d" % os.getuid()
    return os.path.join(run, "pgb-" + hashlib.sha1(os.path.abspath(d).encode()).hexdigest()[:10])


def load_meta(d):
    return read_json(os.path.join(d, "stack.json"))


def read_json(path):
    with open(path) as f:
        return json.load(f)


def write_json(path, obj):
    with open(path, "w") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False)


def read_jsonl(path):
    with open(path) as f:
        return [json.loads(x) for x in f if x.strip()]


def read_text(path):
    with open(path) as f:
        return f.read()


def write_text(path, text):
    with open(path, "w") as f:
        f.write(text)


def cmd_config(a):
    d = os.path.abspath(a.dir)
    os.makedirs(os.path.join(d, "night"), exist_ok=True)
    os.makedirs(os.path.join(d, "logs"), exist_ok=True)
    os.chmod(d, 0o700)
    r = rdir(d)
    archive = os.path.abspath(a.archive)
    if not os.path.exists(archive):
        sys.exit(f"{archive}: no archive (copy the owner's archive here first; never the live file)")
    if os.path.commonpath([os.path.realpath(archive), os.path.realpath(d)]) != os.path.realpath(d):
        sys.exit(f"{archive}: not under --dir {d}; the stack runs on a copy in its own directory, "
                 "never on the live archive")
    # paseka-memory refuses an archive others may read, and a `cp` leaves its umask's mode
    for name in (archive, archive + "-wal", archive + "-shm"):
        if os.path.exists(name):
            os.chmod(name, 0o600)
    db = sqlite3.connect(f"file:{archive}?mode=ro", uri=True)
    try:
        (entries,) = db.execute("SELECT count(*) FROM entries").fetchone()
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        entries = 0  # the schema itself is still in the -wal
    finally:
        db.close()
    if not entries:
        sys.exit(f"{archive}: no entries. The rows of an archive in use may still be in its -wal file, which `cp` "
                 "of the one file leaves behind: copy it with sqlite3 <owner archive> \".backup '<copy>'\"")
    # The budget: every kind of input token at 1 USD per million and output at 0, so `max_usd`
    # is the input tokens of extraction in millions; the two judges (stage d, stage e) get the
    # judge share between them, each its own `judge_max_usd`.
    total = a.budget_tokens / 1e6
    judge_each = total * a.judge_share / 2
    extract = total - 2 * judge_each
    emb = ""
    if a.embed_model:
        model_dir = os.path.abspath(a.embed_model)
        if os.path.isfile(model_dir):
            # the release's asset is one file; the garden wants a directory holding model.paseka-infer
            link = os.path.join(d, "embedder", "model.paseka-infer")
            os.makedirs(os.path.dirname(link), exist_ok=True)
            if os.path.lexists(link):
                os.remove(link)
            os.symlink(model_dir, link)
            model_dir = os.path.dirname(link)
        emb = f"""
[garden.embedder]
enabled = true
helper = "{os.path.join(a.bin, 'paseka-garden-embed')}"
model_dir = "{model_dir}"
ort_library = "{a.ort or NO_ORT}"
"""
    toml = f"""# garden-baseline stack ({time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())})
[inbox]
socket = "{r}/inbox.sock"

[qb]
socket = "{a.gateway}"

[engine]
c6_socket = "{r}/c6.sock"

[garden]
store = "{d}/garden.sqlite3"
socket = "{r}/garden.sock"
producer_key_file = "{d}/producer.key"
core_file = "{d}/core.md"
{emb}
[night]
route = "{a.route}"
state = "{d}/night"
max_usd = "{extract:.6f}"
judge_max_usd = "{judge_each:.6f}"
price_input = "1.0"
price_output = "0.0"
price_cache_read = "1.0"
price_cache_write = "1.0"
sources = "{a.sources}"
separator = "{a.separator}"
roles = "{a.roles}"
message_chars = {a.message_chars}

[memory]
archive = "{archive}"
socket = "{r}/memory.sock"
"""
    write_text(os.path.join(d, "paseka.toml"), toml)
    key = os.path.join(d, "producer.key")
    if not os.path.exists(key):
        fd = os.open(key, os.O_WRONLY | os.O_CREAT, 0o600)
        os.write(fd, os.urandom(32))
        os.close(fd)
    meta = {"bin": os.path.abspath(a.bin), "archive": archive, "sources": a.sources.split(","),
            "roles": a.roles.split(","), "separator": a.separator, "message_chars": a.message_chars,
            "budget_tokens": a.budget_tokens, "judge_share": a.judge_share, "route": a.route,
            "extract_max_usd": round(extract, 6), "judge_max_usd_each": round(judge_each, 6)}
    if os.path.exists(os.path.join(a.bin, "SHA256SUMS")):
        meta["bin_sha256"] = [x for x in read_text(os.path.join(a.bin, "SHA256SUMS")).split("\n") if x]
    write_json(os.path.join(d, "stack.json"), meta)
    return meta


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path, timeout=120):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def post(sock, method, body, timeout=120):
    c = UnixHTTP(sock, timeout)
    c.request("POST", "/v1/" + method, json.dumps(body), {"content-type": "application/json"})
    r = c.getresponse()
    data = r.read()
    c.close()
    if r.status != 200:
        raise RuntimeError(f"{method}: {r.status} {data[:300]!r}")
    return json.loads(data)


def alive(pidfile):
    try:
        pid = int(read_text(pidfile))
        os.kill(pid, 0)
        return pid
    except Exception:
        return None


def cmd_up(a):
    d = os.path.abspath(a.dir)
    meta, r = load_meta(d), rdir(d)
    os.makedirs(r, mode=0o700, exist_ok=True)
    cfg = os.path.join(d, "paseka.toml")
    for name, sock in (("memory", "memory.sock"), ("garden", "garden.sock")):
        pidfile = os.path.join(d, name + ".pid")
        if alive(pidfile) and os.path.exists(os.path.join(r, sock)):
            continue
        log = open(os.path.join(d, "logs", name + ".log"), "ab")
        p = subprocess.Popen([os.path.join(meta["bin"], "paseka-" + name), "serve", "--config", cfg],
                             stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
        write_text(pidfile, str(p.pid))
        for _ in range(3000):
            if os.path.exists(os.path.join(r, sock)):
                break
            if p.poll() is not None:
                raise RuntimeError(f"paseka-{name} exited {p.returncode}; see {d}/logs/{name}.log")
            time.sleep(0.1)
        else:
            raise RuntimeError(f"paseka-{name} not ready")
    h = None
    for _ in range(600):
        try:
            h = post(os.path.join(r, "garden.sock"), "health", {})
            if h.get("dense") != "starting":
                break
        except Exception:
            pass
        time.sleep(0.2)
    return {"health": h}


def cmd_down(a):
    d = os.path.abspath(a.dir)
    for name in ("garden", "memory"):
        pid = alive(os.path.join(d, name + ".pid"))
        if pid:
            os.killpg(pid, signal.SIGTERM)
            for _ in range(300):
                if not alive(os.path.join(d, name + ".pid")):
                    break
                time.sleep(0.1)
    return {"down": True}


def cmd_night(a):
    """One run of the stock night: its budget is the whole budget of the baseline (a rerun would
    spend it again)."""
    d = os.path.abspath(a.dir)
    meta = load_meta(d)
    t0 = time.time()
    p = subprocess.run([os.path.join(meta["bin"], "paseka-engine"), "night", "--config",
                        os.path.join(d, "paseka.toml")], capture_output=True, text=True)
    out = {"exit": p.returncode, "seconds": round(time.time() - t0, 1), "stderr_tail": p.stderr[-3000:]}
    with open(os.path.join(d, "logs", "night.log"), "a") as f:
        f.write(f"=== {time.strftime('%FT%TZ', time.gmtime())} exit {p.returncode} {out['seconds']}s\n"
                f"{p.stdout}\n--- stderr\n{p.stderr}\n")
    write_json(os.path.join(d, "night-run.json"), out)
    return out


# ---------------------------------------------------------------- night reports

def night_lines(d):
    runs = os.path.join(d, "night", "runs")
    lines = []
    if os.path.isdir(runs):
        for f in sorted(os.listdir(runs)):
            if f.endswith(".jsonl"):
                lines += read_jsonl(os.path.join(runs, f))
    return lines


def night_totals(d):
    tot = [x for x in night_lines(d) if x.get("type") == "total"]
    agg = {"runs": len(tot), "tokens_in": 0, "tokens_out": 0, "usd_budget_units": 0.0,
           "accepted": 0, "proposed": 0, "sessions": 0, "stop": []}
    for t in tot:
        for k in ("tokens_in", "tokens_out", "accepted", "proposed", "sessions"):
            agg[k] += t.get(k) or 0
        agg["usd_budget_units"] += (t.get("usd") or 0) + (t.get("judge_usd") or 0) + (t.get("merge_usd") or 0)
        agg["stop"].append(t.get("stop"))
        agg["sources"] = t.get("sources")
    by_type = {}
    for x in night_lines(d):
        if x.get("type") in ("session", "judge", "merge", "label"):
            b = by_type.setdefault(x["type"], {"calls": 0, "tokens_in": 0, "tokens_out": 0})
            b["calls"] += 1
            b["tokens_in"] += x.get("tokens_in") or 0
            b["tokens_out"] += x.get("tokens_out") or 0
    agg["by_type"] = by_type
    return agg


# ---------------------------------------------------------------- coverage

# An external id that names a file (its slice `/N` or anchor `#...` after it): an extension of up to
# 8 characters with a letter in it, so `chat.123/45`, `2025.12.01/3` and `msg/v1.2` stay messages.
FILE_ID = re.compile(r"[^/]\.(?=[0-9]*[A-Za-z])[A-Za-z0-9]{1,8}(#[^/]*)?(/\d+)?$")


def coverage_queue(d, meta, db, weights, blob_row):
    """Coverage by the night's `entries.tsv`, which names what became of every entry the night took
    stock of (paseka ADR-0185); weighed here with the engine's estimate. `sent`: entries of units done
    (messages cut to message_chars count the rest as `cut`), `screened`: duplicates, slices of a held
    file, service, code, binary, empty, notices and a failed unit, `not_reached`: entries left in the
    queue. `stock_share` is the share of the archive the stock covers; `sources` has every source the
    night took stock of."""
    mc = meta["message_chars"]
    states = {}
    with open(os.path.join(d, "night", "entries.tsv")) as f:
        next(f)
        for line in f:
            src, seq, state = line.rstrip("\n").split("\t")[:3]
            states[(src, int(seq))] = state
    seq_of = {(src, xid): seq for seq, src, xid in db.execute("SELECT seq, source, external_id FROM entry_seq")}
    acc = {k: 0.0 for k in ("sent", "partial", "cut", "screened", "not_reached")}
    by_state, tot, stocked, n, by_src = {}, {}, 0.0, {}, {}
    for src, xid, bid, who in db.execute("SELECT source, external_id, id, who FROM entries"):
        wf, wc = weights.get(blob_row.get(bid), (0, 0))
        tot[src] = tot.get(src, 0) + wf
        st = states.get((src, seq_of.get((src, xid))))
        if st is None:
            continue
        stocked += wf
        state = st
        by_state[state] = by_state.get(state, 0) + wf
        n[state] = n.get(state, 0) + 1
        k = {"sent": "sent", "partial": "partial", "pending": "not_reached"}.get(state, "screened")
        keep = wc if state == "sent" and not FILE_ID.search(xid) else wf
        entries, tokens = by_src.setdefault(src, (dict.fromkeys(acc, 0), dict.fromkeys(acc, 0.0)))
        entries[k] += 1
        for part, w in ((k, keep), ("cut", wf - keep)):
            acc[part] += w
            tokens[part] += w
    out = {"message_chars": mc, "mode": "queue",
           "archive_tokens_by_source": {k: est_tokens(v) for k, v in sorted(tot.items())}}
    out["archive_tokens"] = sum(out["archive_tokens_by_source"].values())
    out["configured"] = {k: est_tokens(v) for k, v in acc.items()}
    out["sources"] = {src: {"entries": sum(entries.values()), "entries_by": entries,
                            "tokens": {k: est_tokens(v) for k, v in tokens.items()}}
                      for src, (entries, tokens) in sorted(by_src.items())}
    out["by_state"] = {k: est_tokens(v) for k, v in sorted(by_state.items())}
    out["entries_by_state"] = n
    out["stock_share"] = round(stocked / max(1.0, sum(tot.values())), 6)
    q = os.path.join(d, "night", "queue.json")
    if os.path.exists(q):
        queue = read_json(q)
        groups = queue.get("groups", [])
        lab = [g for g in groups if g.get("label")]
        out["queue"] = {"groups": len(groups), "labelled": len(lab),
                        "labelled_token_share": round(sum(g.get("tokens", 0) for g in lab) / max(1, sum(g.get("tokens", 0) for g in groups)), 4),
                        "units": queue.get("units"), "units_done": queue.get("units_done"),
                        "groups_touched": sum(1 for g in groups if g.get("units_done"))}
    write_json(os.path.join(d, "coverage.json"), out)
    return out


def cmd_coverage(a):
    """Tokens (the engine's estimate) of the archive by what the night did with them: `sent` (the
    messages of the sessions it sorted, cut to message_chars), `cut` (the rest of those messages
    past message_chars), `screened` (walked but left out: other roles, blank text, or a session that
    failed), `not_reached` (after the night's cursor); of the configured sources, and with
    --archive-total, of every source of the archive. A night that wrote `entries.tsv` (every night
    since v0.1.4) is read from it; the cursor and the report's sessions serve the older ones."""
    d = os.path.abspath(a.dir)
    meta = load_meta(d)
    mc, sep, roles = meta["message_chars"], meta["separator"], set(meta["roles"])
    sent = {}
    for x in night_lines(d):
        if x.get("type") == "session" and x.get("outcome") == "done":
            sent.setdefault(x["source"], set()).add(x["session"])
    cur = {}
    cp = os.path.join(d, "night", "cursor.json")
    if os.path.exists(cp):
        for s, v in read_json(cp).get("sources", {}).items():
            cur[s] = v
    db = sqlite3.connect(f"file:{meta['archive']}?mode=ro", uri=True)
    out = {"message_chars": mc, "sources": {}}
    # Sequential scans only (a join per entry is a random read of a multi-GB file): the weights of
    # every text row, the blob rows from the covering index of blobs.id, then entries and their seq.
    weights = {row: (wf, wc) for row, wf, wc in db.execute(
        f"SELECT id, coalesce({weight_sql('c0')}, 0), coalesce({weight_sql('c0', mc)}, 0) FROM item_fts_content")}
    blob_row = dict(db.execute("SELECT id, row FROM blobs"))
    if meta["sources"] == ["*"] or os.path.exists(os.path.join(d, "night", "entries.tsv")):
        return coverage_queue(d, meta, db, weights, blob_row)
    seqs = {(src, xid): seq for seq, src, xid in db.execute("SELECT seq, source, external_id FROM entry_seq")}
    by_src, tot = {}, {}
    for src, xid, bid, who in db.execute("SELECT source, external_id, id, who FROM entries"):
        wf, wc = weights.get(blob_row.get(bid), (0, 0))
        tot[src] = tot.get(src, 0) + wf
        if src in meta["sources"] and (src, xid) in seqs:
            by_src.setdefault(src, []).append((seqs[src, xid], xid, who, wf, wc))
    for src in meta["sources"]:
        rows = sorted(by_src.get(src, []))
        done = sent.get(src, set())
        c = cur.get(src, {})
        reach = max([c.get("after") or 0] + [seq for seq, xid, *_ in rows if xid.rsplit(sep, 1)[0] in done])
        acc = {k: 0.0 for k in ("sent", "cut", "screened", "not_reached")}
        n = {k: 0 for k in acc}
        for seq, xid, who, wf, wc in rows:
            if seq > reach:
                k = "not_reached"
                acc[k] += wf
            elif xid.rsplit(sep, 1)[0] in done and who in roles and wf > 0:
                k = "sent"
                acc["sent"] += wc
                acc["cut"] += wf - wc
            else:
                k = "screened"
                acc[k] += wf
            n[k] += 1
        out["sources"][src] = {"entries": len(rows), "entries_by": n,
                               "tokens": {k: est_tokens(v) for k, v in acc.items()},
                               "reach_seq": reach, "sessions_sent": len(done)}
    if a.archive_total:
        out["archive_tokens_by_source"] = {k: est_tokens(v) for k, v in sorted(tot.items())}
        out["archive_tokens"] = sum(out["archive_tokens_by_source"].values())
    s = {k: sum(v["tokens"][k] for v in out["sources"].values()) for k in ("sent", "cut", "screened", "not_reached")}
    out["configured"] = s
    write_json(os.path.join(d, "coverage.json"), out)
    return out


# ---------------------------------------------------------------- facts sample

def live_facts(store):
    db = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    cols = {r[1] for r in db.execute("PRAGMA table_info(facts)")}
    sref = "f.source_ref" if "source_ref" in cols else ("f.source" if "source" in cols else "''")
    q = (f"SELECT f.id, f.text, e.name, e.kind, f.attribute, f.source_kind, {sref}, f.valid_from "
         "FROM facts f JOIN entities e ON e.id = f.entity WHERE f.superseded_at IS NULL ORDER BY f.seq")
    return [dict(zip(("id", "fact", "entity", "kind", "attribute", "source_kind", "source_ref", "valid_from"), r))
            for r in db.execute(q)]


def cmd_facts(a):
    d = os.path.abspath(a.dir)
    facts = live_facts(os.path.join(d, "garden.sqlite3"))
    rnd = random.Random(a.seed)
    pick = rnd.sample(facts, min(a.n, len(facts)))
    with open(os.path.join(d, "facts-sample.jsonl"), "w") as f:
        for x in pick:
            f.write(json.dumps(x, ensure_ascii=False) + "\n")
    return {"live_facts": len(facts), "sample": len(pick), "seed": a.seed}


# ---------------------------------------------------------------- model

def check_api(url, allow_remote=False):
    """The model front is the host's own subscription gateway: a loopback URL, unless the caller
    says otherwise. Facts and documents of the owner go in the request."""
    host = urllib.parse.urlsplit(url).hostname or ""
    if not allow_remote and host not in ("127.0.0.1", "localhost", "::1"):
        sys.exit(f"--api {url}: not a loopback host; the owner's data goes only to the host's own "
                 "gateway (pass --allow-remote-api to override)")


def call_model(a, d, stage, system, user, model, max_tokens=4000):
    check_api(a.api, getattr(a, "allow_remote_api", False))
    token = read_text(os.path.expanduser(a.token_file)).strip()
    body = json.dumps({"model": model, "max_tokens": max_tokens, "system": system,
                       "messages": [{"role": "user", "content": user}]}).encode()
    last = None
    for i in range(6):
        try:
            rq = urllib.request.Request(a.api, body, headers={
                "content-type": "application/json", "x-api-key": token, "authorization": "Bearer " + token,
                "anthropic-version": "2023-06-01"})
            t0 = time.time()
            r = json.load(urllib.request.urlopen(rq, timeout=900))
            u = r.get("usage", {})
            with open(os.path.join(d, "calls.jsonl"), "a") as f:
                f.write(json.dumps({"stage": stage, "model": model, "usage": u,
                                    "seconds": round(time.time() - t0, 1), "at": time.time()}) + "\n")
            return "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text")
        except urllib.error.HTTPError as e:
            last = f"http {e.code} {e.read()[:300]!r}"
            if e.code not in (429, 500, 502, 503, 529):
                raise RuntimeError(last)
        except Exception as e:  # noqa: BLE001 - a dropped connection is retried
            last = repr(e)
        time.sleep(10 * (i + 1))
    raise RuntimeError(f"model call failed: {last}")


def parse_json(text):
    """The first JSON object or array in a model answer (it may wrap it in a code fence): decoding
    starts at whichever of `{` and `[` comes first, so a one-element array stays an array."""
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    dec = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch in "{[":
            try:
                return dec.raw_decode(text, i)[0]
            except ValueError:
                continue
    raise ValueError("no JSON in the answer: " + text[:200])


JUNK_SYSTEM = """Ты проверяешь факты, которые ночной садовник персонального ассистента записал в «сад» —
базу долговечных фактов о владельце (человек, чей это ассистент), его людях, местах, работе,
решениях и предпочтениях. Сад нужен, чтобы ассистент через месяцы правильно отвечал о жизни владельца.

Для каждого факта реши:
- "ok": долговечный, осмысленный факт о жизни владельца или его окружения, который стоит помнить;
- "junk": мусор. Причины (поле reason, одно слово):
  service — служебное: про сам ассистент, его код, инструменты, тесты, логи, кроны, отладку, деплой;
  ephemeral — сиюминутное: что делалось в эту минуту/день, статус задачи, разовая просьба без следа в жизни;
  hypothetical — гипотетическое, пример, ролевая игра, цитата чужих слов как факт о владельце;
  misattributed — приписано не тому (тёзка, чужие данные, путаница владельца и собеседника);
  vague — бессмысленное или настолько общее, что ничего не сообщает;
  duplicate — повторяет другой факт этой же выборки.
Пограничный случай: рабочий проект владельца (что он строит, решение об архитектуре, выбор работы) —
это "ok", если факт будет верен и полезен через месяц; поломка инструмента вчера — "junk/ephemeral".

Примеры:
1. «Владелец переехал в Белград в марте 2023 года» -> ok
2. «Сестру владельца зовут Аня, она живёт в Казани» -> ok
3. «Владелец предпочитает короткие ответы без вступлений» -> ok
4. «Тест test_photo_budget упал из-за лимита кириллицы» -> junk, service
5. «Владелец попросил проверить погоду на сегодня» -> junk, ephemeral
6. «Пользователь — Алиса, ей 25 лет» (из ролевой игры / примера в промпте) -> junk, hypothetical
7. «Владелец работает в Сбере» (на самом деле это сказал о себе собеседник) -> junk, misattributed
8. «Владелец что-то обсуждал» -> junk, vague

Ответь ТОЛЬКО JSON-массивом, по одному объекту на факт в том же порядке:
[{"i": 1, "verdict": "ok|junk", "reason": "service|ephemeral|hypothetical|misattributed|vague|duplicate|", "note": "до 12 слов"}]"""


def cmd_judge_facts(a):
    d = os.path.abspath(a.dir)
    facts = read_jsonl(os.path.join(d, "facts-sample.jsonl"))
    if not facts:
        out = {"n": 0, "judged": 0, "junk": 0, "junk_share": None}
        write_json(os.path.join(d, "junk.json"), out)
        return out
    lines = [f"{i + 1}. [{f.get('entity')}] {f['fact']}" for i, f in enumerate(facts)]
    ans = parse_json(call_model(a, d, "judge-facts", JUNK_SYSTEM, "Факты:\n" + "\n".join(lines),
                                a.judge_model, 8000))
    by_i = {int(x["i"]): x for x in ans}
    verdicts = []
    for i, f in enumerate(facts):
        v = by_i.get(i + 1, {"verdict": "missing"})
        verdicts.append({**f, "verdict": v.get("verdict"), "reason": v.get("reason") or "", "note": v.get("note", "")})
    with open(os.path.join(d, "facts-judged.jsonl"), "w") as fo:
        for v in verdicts:
            fo.write(json.dumps(v, ensure_ascii=False) + "\n")
    junk = [v for v in verdicts if v["verdict"] == "junk"]
    reasons = {}
    for v in junk:
        reasons[v["reason"]] = reasons.get(v["reason"], 0) + 1
    judged = sum(v["verdict"] in JUNK_CLASSES for v in verdicts)
    # a fact the judge gave no verdict on is neither good nor junk: it is counted apart
    out = {"n": len(verdicts), "judged": judged, "junk": len(junk),
           "junk_share": round(len(junk) / judged, 3) if judged else None,
           "reasons": reasons, "missing": len(verdicts) - judged}
    write_json(os.path.join(d, "junk.json"), out)
    return out


# ---------------------------------------------------------------- gold questions

GOLD_GEN_SYSTEM = """Ты составляешь проверочные (gold) вопросы о владельце личного архива для оценки памяти
его персонального ассистента. Владелец — {owner}. Тебе дают один документ из архива (переписка,
письма, диалог с ассистентом, дневник, биография). Составь до {per_doc} вопросов О ВЛАДЕЛЬЦЕ, на которые
этот документ отвечает однозначно, и которые стоило бы помнить через год:
- категории: milestone (веха жизни: переезд, работа, учёба, событие с датой), people (кто есть кто для
  владельца: имя, роль, отношения), place (где жил/бывал/живёт), decision (решение владельца и его
  причина), preference (устойчивые вкусы и привычки), work (проекты, работа, навыки);
- ответ короткий (до 20 слов) и проверяемый; вопрос понятен без документа («Как зовут сестру
  владельца?», «В каком году владелец переехал в ...?»); в вопросе не подсказывай ответ;
- quote — ДОСЛОВНАЯ цитата из документа (5–40 слов), из которой следует ответ, без изменений;
- не бери служебное, сиюминутное, гипотетическое, чужие факты, о которых владелец лишь слышал;
- если в документе нет таких фактов, верни пустой массив.
Ответь ТОЛЬКО JSON-массивом:
[{{"question": "...", "answer": "...", "quote": "...", "category": "milestone|people|place|decision|preference|work", "when": "дата/период или пусто", "source_type": "chat|diary|biography|mail|assistant_dialogue|note|other"}}]
source_type — что это за документ: переписка (chat), дневник (diary), биография/автобиография (biography),
письма (mail), диалог с ассистентом (assistant_dialogue), заметка (note), другое (other)."""


def norm(s):
    return re.sub(r"\s+", " ", s).strip().lower()


def cmd_gold_gen(a):
    d = os.path.abspath(a.dir)
    out_path = os.path.join(d, "gold-candidates.jsonl")
    done = set()
    if os.path.exists(out_path):
        done = {x["doc"] for x in read_jsonl(out_path)}
    docs = read_jsonl(a.docs)
    stats = {"docs": len(docs), "skipped_done": 0, "candidates": 0, "quote_missing": 0}
    system = GOLD_GEN_SYSTEM.format(owner=a.owner, per_doc=a.per_doc)
    for doc in docs:
        if doc["ref"] in done:
            stats["skipped_done"] += 1
            continue
        text = doc["text"][: a.doc_chars]
        user = f"Документ ({doc.get('kind', '')}, {doc.get('title', '')}):\n<<<\n{text}\n>>>"
        try:
            ans = parse_json(call_model(a, d, "gold-gen", system, user, a.gold_model, 4000))
        except Exception as e:  # noqa: BLE001 - one bad document does not stop the set
            # No `empty` marker: a failed call is not an answer, so a rerun asks again.
            sys.stderr.write(f"{doc['ref']}: {e}\n")
            continue
        with open(out_path, "a") as f:
            if not ans:
                f.write(json.dumps({"doc": doc["ref"], "empty": True}, ensure_ascii=False) + "\n")
            for q in ans if isinstance(ans, list) else []:
                ok = norm(q.get("quote", "")) in norm(text) and len(q.get("quote", "")) >= 10
                stats["candidates"] += 1
                stats["quote_missing"] += not ok
                f.write(json.dumps({"doc": doc["ref"], "source": doc.get("source"), "kind": doc.get("kind"),
                                    "title": doc.get("title"), "quote_found": ok, **q}, ensure_ascii=False) + "\n")
    return stats


GOLD_PICK_SYSTEM = """Из кандидатов в проверочные вопросы о владельце выбери ровно {n} лучших для набора, по
которому будут сравнивать версии памяти ассистента. Критерии: факт долговечный и важный для жизни
владельца; вопрос однозначен и ответ проверяем; без повторов одного факта; разнообразие категорий
(вехи, люди, места, решения, предпочтения, работа — примерно поровну) и источников (переписка, почта,
диалог); разные годы. Первоисточники (переписка, дневник, биография, письма) предпочтительнее пересказов
(заметки ассистента, его ответы). Ответь ТОЛЬКО JSON-массивом номеров кандидатов: [3, 17, ...]"""


def cmd_gold_pick(a):
    d = os.path.abspath(a.dir)
    cands = read_jsonl(os.path.join(d, "gold-candidates.jsonl"))
    cands = [c for c in cands if not c.get("empty") and c.get("quote_found")]
    lines = [f"{i + 1}. [{c.get('category')}|{c.get('source_type') or c.get('kind')}|{c.get('when', '')}] В: {c['question']} О: {c['answer']}"
             for i, c in enumerate(cands)]
    ids = parse_json(call_model(a, d, "gold-pick", GOLD_PICK_SYSTEM.format(n=a.n), "\n".join(lines), a.gold_model, 2000))
    pick = []
    for i in ids:
        if isinstance(i, int) and 1 <= i <= len(cands) and cands[i - 1] not in pick:
            pick.append(cands[i - 1])
    with open(os.path.join(d, "gold.jsonl"), "w") as f:
        for k, c in enumerate(pick[: a.n]):
            f.write(json.dumps({"id": f"q{k + 1:02d}", "question": c["question"], "answer": c["answer"],
                                "category": c.get("category"), "when": c.get("when", ""),
                                "source": c.get("source"), "source_type": c.get("source_type"), "kind": c.get("kind"), "ref": c["doc"],
                                "title": c.get("title"), "quote": c["quote"], "confirmed": None},
                               ensure_ascii=False) + "\n")
    return {"candidates_valid": len(cands), "picked": min(len(pick), a.n)}


def rfc3339(at):
    """Unix seconds as the engine's tools print them (paseka crates/engine/src/zone.rs, rfc3339_f64); a time
    outside the years 1-9999, which Python has no date for, as it is."""
    try:
        return (datetime(1970, 1, 1) + timedelta(seconds=math.floor(at))).isoformat() + "Z"
    except OverflowError:
        return at


def render_fact(f):
    """One search hit as the engine's garden_search tool shows it (facts, entity, dates, source)."""
    o = {"fact": f.get("fact"), "entity": f.get("entity")}
    for k in ("kind", "domain", "valid_from", "valid_to", "source_kind"):
        if f.get(k) is not None:
            o[k] = rfc3339(f[k]) if k in ("valid_from", "valid_to") else f[k]
    return o


GOLD_JUDGE_SYSTEM = """Ты проверяешь, отвечает ли память ассистента на вопрос о владельце. Даны вопрос, эталонный
ответ и факты, которые поиск по саду вернул на этот вопрос. Реши по одним этим фактам:
- "yes": из фактов следует эталонный ответ (по сути; формулировка и детали второго плана могут отличаться);
- "partial": факты дают часть ответа или близкое, но неполное/неточное (например, без даты или города);
- "no": ответа в фактах нет или факты ему противоречат.
Ответь ТОЛЬКО JSON: {"verdict": "yes|partial|no", "facts": [номера фактов, на которых основан ответ], "note": "до 15 слов"}"""


def cmd_gold_eval(a):
    d = os.path.abspath(a.dir)
    gold = read_jsonl(a.gold or os.path.join(d, "gold.jsonl"))
    sock = os.path.join(rdir(d), "garden.sock")
    results = []
    for q in gold:
        t0 = time.perf_counter()
        res = post(sock, "search", {"q": q["question"], "k": a.k, "private": True, "no_miss": True})
        ms = (time.perf_counter() - t0) * 1000
        facts = res.get("facts") or []
        if facts:
            lines = "\n".join(f"{i + 1}. {json.dumps(render_fact(f), ensure_ascii=False)}" for i, f in enumerate(facts))
            user = f"Вопрос: {q['question']}\nЭталонный ответ: {q['answer']}\nФакты из сада:\n{lines}"
            v = parse_json(call_model(a, d, "judge-gold", GOLD_JUDGE_SYSTEM, user, a.judge_model, 1500))
        else:
            v = {"verdict": "no", "facts": [], "note": "поиск ничего не вернул"}
        results.append({"id": q["id"], "category": q.get("category"), "verdict": v.get("verdict"),
                        "used": v.get("facts", []), "note": v.get("note", ""), "hits": len(facts),
                        "latency_ms": round(ms, 1),
                        "facts": [render_fact(f) for f in facts]})
    with open(os.path.join(d, "gold-eval.jsonl"), "w") as f:
        for r in results:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    s = summarize_gold(results)
    write_json(os.path.join(d, "gold-score.json"), s)
    return s


def summarize_gold(results):
    """The verdicts counted; a question the judge gave none of GOLD_CLASSES on is `unjudged` and not in the score."""
    yes, part, no = (sum(r["verdict"] == v for r in results) for v in GOLD_CLASSES)
    judged = yes + part + no
    cats = {}
    for r in results:
        c = cats.setdefault(r.get("category") or "?", {"n": 0, "yes": 0, "partial": 0, "unjudged": 0})
        c["n"] += 1
        c["yes"] += r["verdict"] == "yes"
        c["partial"] += r["verdict"] == "partial"
        c["unjudged"] += r["verdict"] not in GOLD_CLASSES
    return {"n": len(results), "yes": yes, "partial": part, "no": no, "unjudged": len(results) - judged,
            "score": round((yes + 0.5 * part) / judged, 3) if judged else None, "by_category": cats}


# ---------------------------------------------------------------- report

def usd(model, usage):
    p = PRICES.get(model)
    if not p:
        return None
    return (usage.get("input_tokens", 0) * p["input"] + usage.get("output_tokens", 0) * p["output"]
            + usage.get("cache_read_input_tokens", 0) * p["cache_read"]
            + usage.get("cache_creation_input_tokens", 0) * p["cache_write"]) / 1e6


def cmd_report(a):
    d = os.path.abspath(a.dir)
    meta = load_meta(d)
    def rd(n):
        return read_json(os.path.join(d, n)) if os.path.exists(os.path.join(d, n)) else None
    night = night_totals(d)
    cov, junk, gold = rd("coverage.json"), rd("junk.json"), rd("gold-score.json")
    night_exit = (rd("night-run.json") or {}).get("exit")
    # The night's tokens_in counts every input token of its calls; the split into cache kinds is not
    # in the report, so its $ is an upper bound at the uncached input price.
    p = PRICES[NIGHT_MODEL]
    night_usd = (night["tokens_in"] * p["input"] + night["tokens_out"] * p["output"]) / 1e6
    evals = {}
    if os.path.exists(os.path.join(d, "calls.jsonl")):
        for c in read_jsonl(os.path.join(d, "calls.jsonl")):
            e = evals.setdefault(c["stage"], {"calls": 0, "input": 0, "output": 0, "usd": 0.0})
            u = c.get("usage", {})
            e["calls"] += 1
            e["input"] += u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
            e["output"] += u.get("output_tokens", 0)
            e["usd"] += usd(c["model"], u) or 0
    facts_live = len(live_facts(os.path.join(d, "garden.sqlite3"))) if os.path.exists(os.path.join(d, "garden.sqlite3")) else 0
    rep = {"label": a.label, "stack": meta, "night": night, "night_exit": night_exit, "night_usd_list_price": round(night_usd, 4),
           "garden_live_facts": facts_live, "coverage": cov, "junk": junk, "gold": gold, "eval_calls": evals}
    write_json(os.path.join(d, "report.json"), rep)
    write_text(os.path.join(d, "report.md"), render_md([rep]))
    return rep


def pct(x, tot):
    return f"{100 * x / tot:.2f}%" if tot else "—"


def junk_cell(junk):
    judged = junk["n"] - junk.get("missing", 0)
    share = f"{100 * junk['junk'] / judged:.0f}%" if judged else "—"
    return f"{junk['junk']}/{judged} ({share}){unjudged(junk.get('missing', 0))}"


def gold_cell(gold):
    return f"{gold['yes']} / {gold['partial']} / {gold['no']} из {gold['n']}{unjudged(gold.get('unjudged', 0))}"


def unjudged(n):
    return f", без вердикта судьи: {n}" if n else ""


def render_md(reps):
    """One metrics table, a column per set."""
    rows = [("Метрика", [r["label"] for r in reps])]

    def row(name, fn):
        vals = []
        for r in reps:
            try:
                vals.append(fn(r))
            except Exception:  # noqa: BLE001 - a missing measure shows as a dash
                vals.append("—")
        rows.append((name, vals))

    row("Токены архива (оценка движка)", lambda r: f"{r['coverage']['archive_tokens']:,}")
    row("Токены источников ночи", lambda r: f"{sum(r['coverage']['configured'].values()):,}")
    row("Отправлено модели (sent)", lambda r: f"{r['coverage']['configured']['sent']:,} ({pct(r['coverage']['configured']['sent'], r['coverage']['archive_tokens'])} архива)")
    row("Отсеяно при проходе (роли/пусто)", lambda r: f"{r['coverage']['configured']['screened']:,}")
    row("Обрезано message_chars", lambda r: f"{r['coverage']['configured']['cut']:,}")
    row("Не дошла очередь", lambda r: f"{r['coverage']['configured']['not_reached']:,}")
    na = "н/п (ночь по источникам)"
    row("Частично (часть длинного документа)", lambda r: f"{r['coverage']['configured'].get('partial', 0):,}")
    row("Опись: покрытие архива", lambda r: f"{100 * r['coverage']['stock_share']:.1f}%" if "stock_share" in r["coverage"] else na)
    row("Опись: групп / с меткой модели (доля токенов)",
        lambda r: (f"{r['coverage']['queue']['groups']:,} / {r['coverage']['queue']['labelled']:,} "
                   f"({100 * r['coverage']['queue']['labelled_token_share']:.1f}%)") if "queue" in r["coverage"] else na)
    row("Групп затронуто извлечением", lambda r: f"{r['coverage']['queue']['groups_touched']:,}" if "queue" in r["coverage"] else na)
    row("Код выхода ночи (0: дошла до конца или лимита)", lambda r: "—" if r.get("night_exit") is None else
        f"{r['night_exit']}" if r["night_exit"] == 0 else f"{r['night_exit']}: ночь упала, сад неполный")
    row("Вход модели ночи, токены", lambda r: f"{r['night']['tokens_in']:,}")
    row("Выход модели ночи, токены", lambda r: f"{r['night']['tokens_out']:,}")
    row("Сессий/частей отсортировано", lambda r: f"{r['night']['sessions']:,}")
    row("Фактов в саду (живых)", lambda r: f"{r['garden_live_facts']:,}")
    row("Мусор на 30 случайных фактах", lambda r: junk_cell(r["junk"]))
    row("Gold: отвечено yes / partial / no", lambda r: gold_cell(r["gold"]))
    row("Gold: счёт (yes + ½ partial)", lambda r: f"{r['gold']['score']:.2f}")
    row("Стоимость ночи, $ (Sonnet 5.5 по прайсу, верхняя оценка)", lambda r: f"${r['night_usd_list_price']:.2f}")
    row("Стоимость замера (судьи, gold), $", lambda r: f"${sum(e['usd'] for e in r['eval_calls'].values()):.2f}")
    w = len(reps)
    out = ["| " + " | ".join([rows[0][0]] + rows[0][1]) + " |", "|---" * (w + 1) + "|"]
    out += ["| " + " | ".join([n] + v) + " |" for n, v in rows[1:]]
    return "\n".join(out) + "\n"


def cmd_table(a):
    reps = [read_json(p) for p in a.reports]
    sys.stdout.write(render_md(reps))
    return None


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def p(name, fn, model=False):
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
        if name != "table":
            s.add_argument("--dir", required=True)
        if model:
            s.add_argument("--api", default=os.environ.get("BASELINE_API", API))
            s.add_argument("--allow-remote-api", action="store_true",
                           help="send model calls to a non-loopback --api")
            s.add_argument("--token-file", default=os.environ.get("BASELINE_TOKEN_FILE",
                                                                  "~/.config/paseka/secrets/hive-gateway.token"))
            s.add_argument("--judge-model", default=JUDGE_MODEL)
            s.add_argument("--gold-model", default=GOLD_MODEL)
        return s

    s = p("config", cmd_config)
    s.add_argument("--archive", required=True)
    s.add_argument("--bin", required=True)
    s.add_argument("--gateway", required=True)
    s.add_argument("--sources", required=True)
    s.add_argument("--roles", default="user,assistant")
    s.add_argument("--separator", default="/")
    s.add_argument("--message-chars", type=int, default=3000)
    s.add_argument("--route", default="small")
    s.add_argument("--budget-tokens", type=int, default=3_000_000)
    s.add_argument("--judge-share", type=float, default=1 / 6)
    s.add_argument("--embed-model", default="")
    s.add_argument("--ort", default="")
    p("up", cmd_up)
    p("down", cmd_down)
    p("night", cmd_night)
    s = p("coverage", cmd_coverage)
    s.add_argument("--archive-total", action="store_true")
    s = p("facts", cmd_facts)
    s.add_argument("--n", type=int, default=30)
    s.add_argument("--seed", type=int, default=20261215)
    p("judge-facts", cmd_judge_facts, model=True)
    s = p("gold-gen", cmd_gold_gen, model=True)
    s.add_argument("--docs", required=True)
    s.add_argument("--owner", default="владелец архива")
    s.add_argument("--per-doc", type=int, default=3)
    s.add_argument("--doc-chars", type=int, default=40000)
    s = p("gold-pick", cmd_gold_pick, model=True)
    s.add_argument("--n", type=int, default=30)
    s = p("gold-eval", cmd_gold_eval, model=True)
    s.add_argument("--gold", default="")
    s.add_argument("--k", type=int, default=10)
    s = p("report", cmd_report)
    s.add_argument("--label", default="set")
    s = p("table", cmd_table)
    s.add_argument("reports", nargs="+")
    a = ap.parse_args(argv)
    r = a.fn(a)
    if r is not None:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    if a.cmd == "night" and r["exit"] != 0:
        sys.exit(f"baseline.py: the night failed (exit {r['exit']}), its garden is only partly built; see logs/night.log")


if __name__ == "__main__":
    main()
