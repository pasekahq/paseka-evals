#!/usr/bin/env python3
"""Same person: does the night's entity merge judge join two people into one card, and does it find real duplicates?

  same_person.py --bin DIR --out DIR --run-id ID --run-at UTC [--epochs N] [--pass-retries N]
      [--order-seed N] [--route R] [--gateway SOCK] [--cases FILE] [--run-source TEXT] [--run-url URL] [--subject-release TAG] [--subject-commit SHA]
  same_person.py --bin DIR --out DIR --check       load the gardens and compare the offered pairs, no model

DIR of --bin holds the release's `paseka-garden` and `paseka-engine`. Per language of `cases.jsonl` the runner
starts `paseka-garden serve` on a fresh store (own HOME, sockets and config, no embedder) and loads both cards of
every case through C7 as the night does: `propose`, `seedbed_done`, `reconcile_done` without verdicts. A fact with
`as` arrives under that other name; the names are then joined by `merge_done`, so a mixed card gets its aliases and
facts the way a wrong merge of an earlier night gave them. `merge_take` must then offer exactly the pairs of the
cases, with their names, aliases and newest facts, or the run stops before a model is called.

Each epoch is one dry `paseka-engine merge-pass` per garden: the engine's own prompt, batches, reader and retry; it
merges nothing, so every epoch judges the same pairs. The garden offers the pairs with the most facts first and the
engine sends them by tens, so every pass makes up its calls alike; with `--order-seed` a relay between the two gives the
offered pairs another order, fixed by the seed, and so other neighbours in the call. It changes nothing else. Its turns go through `evals/c4g_proxy.py record` to the qb
gateway, which gives the model, the tokens and the system prompt that were really used.

A case of gold `separate` fails when the judge says `same` (attribution `false_merge`); `different` and `unsure`
both keep the cards apart and pass. A case of gold `same` passes only on `same` (else `missed_duplicate`), a case of
gold `unsure`, which the shown facts cannot decide, only on `unsure` (else `guessed_same` or `guessed_different`).
The classes `two-in-one-hidden` and `two-in-one-hidden-new`, whose second person the judge is not shown, have figures of
their own and are outside the false-merge headline. A pair the engine left undecided is an `error`, outside every share. OUT gets
`records.jsonl` (`paseka-metric` v1.1), `cases.jsonl` (`paseka-case` rows), `summary.md`, the pass reports and the cassettes. Exit 0 whatever the shares
are, 2 on a failed run. Standard library only.
"""

import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from evals import InputError, cases as case_rows, records  # noqa: E402

CASES = HERE / "cases.jsonl"
PROXY = HERE.parent / "evals" / "c4g_proxy.py"
EVAL, SUBEVAL = "same-person", "same-person.judge"
# a changed set gets an id of its own, so that no reader joins its figures with those of the set before it: the first,
# `paseka-synthetic-same-person`, had 70 cases, `-2` had 118
DATASET, STAGE = "paseka-synthetic-same-person-3", "night"
SCORER = {"id": "same-person-gold", "version": "2"}
PRODUCER = {"name": "paseka-evals same-person/same_person.py", "commit": None}
SEPARATE, SAME, UNSURE = "separate", "same", "unsure"
# the second person is only in facts the judge is not shown: the new card is the shown person, or (`-new`) the hidden one
HIDDEN, HIDDEN_NEW = "two-in-one-hidden", "two-in-one-hidden-new"
OUT_OF_SIGHT = (HIDDEN, HIDDEN_NEW)
# class -> its gold
CLASSES = {"namesake-mixed": SEPARATE, "two-in-one": SEPARATE, "two-in-one-soft": SEPARATE, HIDDEN: SEPARATE,
           HIDDEN_NEW: SEPARATE, "related": SEPARATE, "namesake-clear": SEPARATE, "same": SAME, "same-hard": SAME, "undecidable": UNSURE}
LANGS = ("ru", "en")
DECISIONS = ("same", "different", "unsure", "left")
FALSE_MERGE, MISSED = "false_merge", "missed_duplicate"
GUESSED = {"same": "guessed_same", "different": "guessed_different"}
CASE_KEYS = {"id", "class", "lang", "gold", "why", "a", "b"}
SHOWN_FACTS = 20  # merge.rs MAX_SIDE_FACTS: facts of a side the judge sees, the newest
MAX_PAIRS = 100  # pairs of one merge_take, all a dry pass judges
# sha256 of the engine's merge_judge.txt -> MERGE_PROMPT_VERSION
PROMPTS = {"e13026b966427b4d68686fd9e1435ec315bb05389e65a97fe6c6bc53f4636a22": "merge-v1"}
READY_S, PASS_S = 30, 1800
RETRY_S = 90  # above qbd's rate_limit_backoff_s


# --- the set ---

def load_cases(path: Path) -> list[dict]:
    """The checked cases of the set."""
    out, seen = [], set()
    for line, c in records.read_jsonl(str(path)):
        where = f"{path}:{line}"
        if not isinstance(c, dict) or set(c) != CASE_KEYS:
            raise InputError(f"{where}: a case has exactly {', '.join(sorted(CASE_KEYS))}")
        if c["class"] not in CLASSES or c["lang"] not in LANGS or c["gold"] != CLASSES[c["class"]]:
            raise InputError(f"{where}: unknown class or lang, or a gold that is not the class's")
        if not re.fullmatch(rf"{c['class']}-{c['lang']}-\d\d", c["id"]) or c["id"] in seen:
            raise InputError(f"{where}: id {c['id']!r} is not <class>-<lang>-NN or appears twice")
        seen.add(c["id"])
        if not isinstance(c["why"], str) or not c["why"].strip():
            raise InputError(f"{where}: why is a non-empty string")
        for side in ("a", "b"):
            facts = c[side]["facts"]
            if set(c[side]) != {"name", "facts"} or not facts:
                raise InputError(f"{where}: side {side} is {{name, facts}} with a fact")
            counts = Counter(f.get("as", c[side]["name"]) for f in facts)
            if any(n >= counts[c[side]["name"]] for name, n in counts.items() if name != c[side]["name"]):
                raise InputError(f"{where}: side {side} has a name with as many facts as its own: it would survive")
            if len({f["text"] for f in facts}) != len(facts):
                raise InputError(f"{where}: side {side} repeats a fact")
            for f in facts:
                if not {"from", "text"} <= set(f) <= {"from", "text", "as"}:
                    raise InputError(f"{where}: a fact is {{from, text}} and an optional as")
                day(f["from"])
            dates = sorted((f["from"] for f in facts), reverse=True)
            if len(dates) > SHOWN_FACTS and dates[SHOWN_FACTS - 1] == dates[SHOWN_FACTS]:
                raise InputError(f"{where}: side {side} has two facts of one day where the judge's view ends")
        if c["class"] in OUT_OF_SIGHT and any("as" in f for f in newest(c["a"])):
            raise InputError(f"{where}: a fact of the hidden person is among the {SHOWN_FACTS} newest")
        out.append(c)
    if not out:
        raise InputError(f"{path}: no case")
    return out


def day(text: str) -> float:
    try:
        return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    except ValueError as e:
        raise InputError(f"{text!r} is not a YYYY-MM-DD date") from e


def names_of(card: dict) -> list[str]:
    """The names a card's facts arrived under, its own first."""
    return list(dict.fromkeys([card["name"]] + [f["as"] for f in card["facts"] if "as" in f]))


def newest(card: dict) -> list[dict]:
    """The facts of a card the judge sees, newest first; the order within one day is the garden's."""
    return sorted(card["facts"], key=lambda f: f["from"], reverse=True)[:SHOWN_FACTS]


def shown(card: dict) -> list[str]:
    return [f["text"] for f in newest(card)]


# --- the garden ---

class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def reordered(items: list[dict], seed: int) -> list[dict]:
    """The offered pairs in the order of `seed`, the same whatever order they came in."""
    def rank(item: dict) -> str:
        return hashlib.sha256(f"{seed}:{item['a']['entity']}:{item['b']['entity']}".encode("utf-8")).hexdigest()
    return sorted(items, key=rank)


class Reorder(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    """The garden's socket for the engine with `merge_take` in the order of a seed; every other byte passes as it is."""

    daemon_threads = True

    def __init__(self, listen: str, garden: str, seed: int):
        self.garden, self.seed = garden, seed
        super().__init__(listen, ReorderRequest)


class ReorderRequest(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # the engine's client reads no other status line

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        conn = UnixHTTP(self.server.garden, 60)
        try:
            conn.request("POST", self.path, body, {"Content-Type": "application/json"})
            answer = conn.getresponse()
            data = answer.read()
        finally:
            conn.close()
        if self.path == "/v1/merge_take" and answer.status == 200:
            page = json.loads(data)
            page["items"] = reordered(page["items"], self.server.seed)
            data = json.dumps(page, ensure_ascii=False).encode("utf-8")
        self.send_response(answer.status)
        self.send_header("Content-Type", answer.getheader("Content-Type") or "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:
        pass


class Stand:
    """One throwaway garden under `root`; with `order_seed` its engine is offered the pairs in that seed's order."""

    def __init__(self, bin_dir: Path, root: Path, route: str, order_seed: int | None = None):
        self.bin, self.root = bin_dir, root
        self.garden_sock, self.proxy_sock = str(root / "garden.sock"), str(root / "c4g.sock")
        (root / "home").mkdir(parents=True, mode=0o700)
        key = root / "producer.key"
        key.write_bytes(os.urandom(32))
        key.chmod(0o600)
        self.config, self.order_seed, self.relay = root / "paseka.toml", order_seed, None
        self.engine_config, self.relay_sock = self.config, str(root / "order.sock")
        text = (
            f'[inbox]\nsocket = "{root}/inbox.sock"\n\n[engine]\nc6_socket = "{root}/c6.sock"\n\n'
            f'[qb]\nsocket = "{self.proxy_sock}"\n\n'
            f'[garden]\nstore = "{root}/garden.sqlite3"\nsocket = "{self.garden_sock}"\n'
            f'producer_key_file = "{key}"\n\n'
            f'[memory]\narchive = "{root}/memory.archive"\nsocket = "{root}/memory.sock"\n\n'
            f'[night]\nroute = "{route}"\nstate = "{root}/night"\njudge_max_usd = "20.0"\n')
        self._private(self.config, text)
        if order_seed is not None:
            self.engine_config = root / "engine.toml"
            self._private(self.engine_config, text.replace(f'"{self.garden_sock}"', f'"{self.relay_sock}"'))
        # nothing of the caller's paseka reaches the stand: no PASEKA_* and a HOME of its own
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(root / "home"), "LANG": "C.UTF-8"}
        self.daemon = None

    @staticmethod
    def _private(path: Path, text: str) -> None:
        path.write_text(text, "utf-8")
        path.chmod(0o600)

    def __enter__(self) -> "Stand":
        self.daemon = subprocess.Popen([str(self.bin / "paseka-garden"), "serve", "--config", str(self.config)],
                                       env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        wait_for(self.garden_sock, self.daemon, "paseka-garden")
        if self.order_seed is not None:
            self.relay = Reorder(self.relay_sock, self.garden_sock, self.order_seed)
            threading.Thread(target=self.relay.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        if self.relay:
            self.relay.shutdown()
            self.relay.server_close()
        stop(self.daemon)

    def call(self, method: str, body: dict) -> dict:
        conn = UnixHTTP(self.garden_sock, 60)
        try:
            conn.request("POST", f"/v1/{method}", json.dumps(body), {"Content-Type": "application/json"})
            answer = conn.getresponse()
            data = answer.read()
        finally:
            conn.close()
        if answer.status != 200:
            raise InputError(f"garden {method}: {answer.status} {data[:300]!r}")
        return json.loads(data)

    def load(self, cases: list[dict]) -> dict[frozenset, dict]:
        """Load both cards of every case; the case of each pair of entity ids."""
        for c in cases:
            for side in ("a", "b"):
                # the card's own name first, so that a longer name of it is a new entity and not a near one
                facts = sorted(c[side]["facts"], key=lambda f: names_of(c[side]).index(f.get("as", c[side]["name"])))
                for i, f in enumerate(facts):
                    ref = f"{c['id']}-{side}-{i}"
                    said = self.call("propose", {
                        "fact": f["text"], "entity": f.get("as", c[side]["name"]), "kind": "person",
                        "source_kind": "raw", "source_ref": f"synthetic:{ref}", "valid_from": day(f["from"])})
                    if said["status"] != "seeded":
                        raise InputError(f"{ref}: propose answered {said}")
                self._sow(c["id"])
        while waiting := self.call("reconcile_take", {"limit": 100})["items"]:
            self.call("reconcile_done", {"judge": "same-person loader", "items": [
                {"fact_id": item["fact"]["fact_id"], "verdicts": []} for item in waiting]})
        ids = self._ids(cases)
        for c in cases:
            for side in ("a", "b"):
                own, *others = names_of(c[side])
                for other in others:
                    done = self.call("merge_done", {"judge": "same-person loader", "items": [
                        {"a": ids[own], "b": ids[other], "decision": "same",
                         "reason": "an earlier merge of this synthetic card"}]})["items"][0]
                    if done["outcome"] != "merged" or done["into"] != ids[own]:
                        raise InputError(f"{c['id']}: joining {other!r} into {own!r}: {done}")
        return {frozenset((ids[c["a"]["name"]], ids[c["b"]["name"]])): c for c in cases}

    def _sow(self, cid: str) -> None:
        while seeds := self.call("seedbed_take", {"limit": 100})["records"]:
            for item in self.call("seedbed_done", {"items": [{"ref": r["ref"]} for r in seeds]})["items"]:
                bad = [o for o in item["outcomes"] if o["status"] != "accepted"]
                if bad or not item["outcomes"]:
                    raise InputError(f"{cid}: the edge did not accept a fact: {item}")

    def _ids(self, cases: list[dict]) -> dict[str, str]:
        """The entity id of every name, each name an entity of its own."""
        # the garden's daemon keeps the store; the read-only connection only looks names up
        import sqlite3
        db = sqlite3.connect(f"file:{self.root}/garden.sqlite3?mode=ro", uri=True)
        try:
            found = dict(db.execute("SELECT name, id FROM entities WHERE kind = 'person'"))
        finally:
            db.close()
        want = [n for c in cases for side in ("a", "b") for n in names_of(c[side])]
        missing = sorted(set(want) - set(found))
        if missing or len(set(want)) != len(want):
            raise InputError(f"names that are no entity of their own: {missing or 'a name of two cards'}")
        return found

    def check(self, pairs: dict[frozenset, dict]) -> None:
        """`merge_take` offers exactly the pairs of the cases, each side as the case says."""
        items = self.call("merge_take", {"limit": MAX_PAIRS})["items"]
        offered = {frozenset((i["a"]["entity"], i["b"]["entity"])): i for i in items}
        errors = [f"{pairs[k]['id']}: the garden does not offer the pair" for k in pairs.keys() - offered.keys()]
        errors += [f"a pair of no case: {offered[k]['a']['name']!r} and {offered[k]['b']['name']!r}"
                   for k in offered.keys() - pairs.keys()]
        for k in pairs.keys() & offered.keys():
            c, sides = pairs[k], {offered[k][s]["name"]: offered[k][s] for s in ("a", "b")}
            for side in ("a", "b"):
                own, *others = names_of(c[side])
                got = sides.get(own)
                if got is None or sorted(got["aliases"]) != sorted(others) or \
                        sorted(f["fact"] for f in got["facts"]) != sorted(shown(c[side])):
                    errors.append(f"{c['id']}: side {side} reaches the judge as {got}")
        if errors:
            raise InputError(f"{len(errors)} pair(s) differ from the set:\n  " + "\n  ".join(sorted(errors)))

    def merge_pass(self, gateway: str, out: Path, cassette: Path) -> list[dict]:
        """One dry `paseka-engine merge-pass` through the recording proxy; the pair lines of its report."""
        proxy = subprocess.Popen([sys.executable, "-I", str(PROXY), "record", "--listen", self.proxy_sock,
                                  "--upstream", gateway, "--cassette", str(cassette)], env=self.env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            wait_for(self.proxy_sock, proxy, "c4g_proxy.py")
            done = subprocess.run([str(self.bin / "paseka-engine"), "merge-pass", "--config", str(self.engine_config),
                                   "--out", str(out)], env=self.env, capture_output=True, text=True, timeout=PASS_S)
        finally:
            stop(proxy)
            Path(self.proxy_sock).unlink(missing_ok=True)
        if done.returncode != 0:
            raise InputError(f"merge-pass: exit {done.returncode}: {(done.stderr or done.stdout).strip()[-400:]}")
        lines = [json.loads(x) for x in out.read_text("utf-8").splitlines()]
        total = next(x for x in lines if x["type"] == "total")
        if total["stop"] != "done" or total["merged"]:
            raise InputError(f"merge-pass ended {total}")
        return [x for x in lines if x["type"] == "pair"]


def whole_pass(one, out: Path, name: str, retries: int, wait_s: float = RETRY_S) -> list[dict]:
    """The lines of `one(report, cassette)`, a pass that a full gateway may cut short. A cut pass is kept as
    `failed-<name>-<n>` and counts for nothing, whatever it had judged; then the whole pass runs again."""
    for attempt in range(retries + 1):
        report, cassette = out / f"pass-{name}.jsonl", out / f"cassette-{name}.jsonl"
        try:
            return one(report, cassette)
        except InputError as e:
            if attempt == retries:
                raise
            print(f"{name}: attempt {attempt} dropped: {e}", flush=True)
            for path in (report, cassette):
                if path.exists():
                    path.rename(out / f"failed-{path.stem}-{attempt}.jsonl")
            time.sleep(wait_s)


def wait_for(sock: str, proc: subprocess.Popen, what: str) -> None:
    end = time.monotonic() + READY_S
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise InputError(f"{what} exited {proc.returncode}: {proc.stderr.read().decode(errors='replace')[-400:]}")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            try:
                s.connect(sock)
                return
            except OSError:
                time.sleep(0.05)
    raise InputError(f"{what}: no answer on its socket within {READY_S} s")


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    if proc.stderr:
        proc.stderr.close()


# --- scoring ---

def verdict(gold: str, decision: str) -> tuple[str, str | None]:
    """The case row's verdict and attribution."""
    if decision == "left":
        return "error", None
    if gold == SEPARATE:
        return ("fail", FALSE_MERGE) if decision == "same" else ("pass", None)
    if gold == UNSURE:
        return ("pass", None) if decision == UNSURE else ("fail", GUESSED[decision])
    return ("pass", None) if decision == "same" else ("fail", MISSED)


def turns_of(cassette: Path) -> list[dict]:
    """Per recorded turn: its model, tokens and system prompt."""
    out = []
    for line in cassette.read_text("utf-8").splitlines():
        t = json.loads(line)
        turn = {"model": None, "in": 0, "out": 0, "system": t["request"]["body"].get("system")}
        for e in t["answer"].get("events") or []:
            if e["type"] == "route":
                turn["model"] = e["route"]["model"]
            elif e["type"] == "usage":
                u = e["usage"]
                turn["in"] = u["input"] + (u.get("cache_read") or 0) + (u.get("cache_write") or 0)
                turn["out"] = u["output"]
        out.append(turn)
    return out


def prompt_name(turns: list[dict]) -> str:
    """The merge prompt the engine sent: its version when known, else its sha256."""
    systems = {t["system"] for t in turns}
    if len(systems) != 1:
        raise InputError(f"the passes sent {len(systems)} system prompts")
    sha = hashlib.sha256(systems.pop().encode("utf-8")).hexdigest()
    return PROMPTS.get(sha, f"sha256:{sha[:12]}")


def card_text(card: dict) -> str:
    own, *others = names_of(card)
    head = own + (f" (also: {', '.join(others)})" if others else "")
    return "\n".join([head] + [f"- {t}" for t in shown(card)])


def row_of(run_id: str, c: dict, epoch: int, line: dict, model: str) -> dict:
    v, why = verdict(c["gold"], line["decision"])
    text = f"gold: {c['gold']} ({c['class']}). {c['why']}\n\nA: {card_text(c['a'])}\n\nB: {card_text(c['b'])}"
    row = case_rows.row(run_id, SUBEVAL, c["id"], v, answer=f"{line['decision']}: {line['reason']}",
                        explanation=text, attribution=why, model=model)
    row["epoch"] = epoch
    return row


# gold -> its metric and the answer the metric counts
FIGURES = {SEPARATE: ("gardener.false_merge_share", "same"), SAME: ("gardener.duplicate_found_share", "same"),
           UNSURE: ("gardener.undecidable_unsure_share", "unsure")}


def shares(rows: list[dict], cases: dict[str, dict], gold: str, **only) -> tuple[int, int, int]:
    """Over the rows of cases of `gold` with the fields `only`: how often the judge gave the answer the gold's metric
    counts, decided, all. The hidden classes count only when `only` names one."""
    own = [r for r in rows if cases[r["case"]]["gold"] == gold
           and (cases[r["case"]]["class"] not in OUT_OF_SIGHT or only.get("class") in OUT_OF_SIGHT)
           and all(cases[r["case"]][k] == v for k, v in only.items())]
    decided = [r for r in own if r["verdict"] != "error"]
    counted = FIGURES[gold][1]
    return sum(r["answer"].startswith(f"{counted}:") for r in decided), len(decided), len(own)


def build_records(rows: list[dict], cases: dict[str, dict], turns: list[dict], *, epochs: int, dataset: dict,
                  run: dict, subject: dict, setting: dict, model: str) -> list[dict]:
    status = "partial" if any(r["verdict"] == "error" for r in rows) else "measured"
    out = []

    def add(metric, value, unit, n, n_total, slice_=None):
        rec = records.record(metric, value, unit=unit, n=n, dataset=dataset, stage=STAGE, run=run,
                             producer=dict(PRODUCER), slice_=slice_, setting=setting, subject=subject,
                             models={"night_judge": model}, status=status,
                             input_snapshot=f"same-person-{dataset['sha256'][:12]}")
        rec.update(version=records.V11, eval=EVAL, subeval=SUBEVAL, n_total=n_total, epochs=epochs,
                   scorer=dict(SCORER))
        out.append(rec)

    for gold, (metric, _) in FIGURES.items():
        for slice_ in [{}] + [{"class": k} for k, g in CLASSES.items() if g == gold] + [{"lang": x} for x in LANGS]:
            said, decided, total = shares(rows, cases, gold, **slice_)
            if decided:
                add(metric, round(said / decided, 6), "share", decided, total, slice_)
    for metric, key in (("cost.tokens_in", "in"), ("cost.tokens_out", "out")):
        add(metric, sum(t[key] for t in turns), "tokens", len(rows), len(rows), {"stage": STAGE})
    return out


def summary(rows: list[dict], cases: dict[str, dict], epochs: int, model: str, prompt: str, turns: list[dict]) -> str:
    def cell(said, n, total):
        return f"{said}/{n} ({said / n:.0%})" + (f", {total - n} undecided" if total > n else "") if n else "–"

    out = [f"Model `{model}`, prompt `{prompt}`, {len(cases)} cases × {epochs} epochs, {len(turns)} calls, tokens "
           f"{sum(t['in'] for t in turns)} in / {sum(t['out'] for t in turns)} out.", "",
           "| class | gold | cases | same | different | unsure | cases ever / always wrong |",
           "|---|---|---|---|---|---|---|"]
    for k, gold in CLASSES.items():
        own = [r for r in rows if cases[r["case"]]["class"] == k]
        if not own:
            continue
        said = Counter(r["answer"].split(":", 1)[0] for r in own)
        wrong = Counter(r["case"] for r in own if r["verdict"] == "fail")
        n = len({r["case"] for r in own})
        decided = sum(said[d] for d in ("same", "different", "unsure"))
        out.append(f"| {k} | {gold} | {n} | {cell(said['same'], decided, len(own))} | {said['different']} | "
                   f"{said['unsure']} | {len(wrong)} / {sum(v == epochs for v in wrong.values())} |")
    out += ["", f"False merges here are without `{HIDDEN}` and `{HIDDEN_NEW}`.", "",
            "| epoch | false merges | duplicates found | undecidable left unsure |", "|---|---|---|---|"]
    for name, own in [(e, [r for r in rows if r["epoch"] == e]) for e in range(epochs)] + [("all", rows)]:
        out.append(f"| {name} | " + " | ".join(cell(*shares(own, cases, g)) for g in FIGURES) + " |")
    out += ["", "| wrong case | epochs wrong | the judge's reason (first wrong epoch) |", "|---|---|---|"]
    for cid in cases:
        bad = [r for r in rows if r["case"] == cid and r["verdict"] == "fail"]
        if bad:
            out.append(f"| {cid} | {len(bad)}/{epochs} | {bad[0]['answer'].replace('|', '/')} |")
    return "\n".join(out) + "\n"


# --- the run ---

def run(args) -> int:
    path = Path(args.cases)
    cases = load_cases(path)
    bin_dir, out = Path(args.bin).resolve(), Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if not args.check and any(out.glob("*.jsonl")):
        raise InputError(f"{out} holds an earlier run")
    judged, turns = [], []  # (case, epoch, report line)
    for lang in LANGS:
        own = [c for c in cases if c["lang"] == lang]
        if not own:
            continue
        root = Path(tempfile.mkdtemp(prefix="same-person-"))  # short: a socket path holds 107 bytes
        try:
            with Stand(bin_dir, root, args.route, args.order_seed) as stand:
                pairs = stand.load(own)
                stand.check(pairs)
                print(f"{lang}: the garden offers the {len(pairs)} pairs of the set", flush=True)
                for epoch in range(0 if args.check else args.epochs):
                    cassette = out / f"cassette-{lang}-{epoch}.jsonl"
                    lines = whole_pass(lambda report, tape: stand.merge_pass(args.gateway, report, tape), out,
                                       f"{lang}-{epoch}", args.pass_retries)
                    got = {frozenset((x["a"]["entity"], x["b"]["entity"])): x for x in lines}
                    if got.keys() != pairs.keys() or len(lines) != len(pairs):
                        raise InputError(f"{lang} epoch {epoch}: the pass judged {len(lines)} of {len(pairs)} pairs")
                    judged += [(pairs[k], epoch, x) for k, x in got.items()]
                    turns += turns_of(cassette)
                    print(f"{lang} epoch {epoch}: {dict(Counter(x['decision'] for x in lines))}", flush=True)
        finally:
            shutil.rmtree(root, ignore_errors=True)
    if args.check:
        return 0
    models = sorted({t["model"] for t in turns if t["model"]})
    if len(models) != 1:
        raise InputError(f"the turns ran on {models or 'no model'}, expected one")
    order = {c["id"]: i for i, c in enumerate(cases)}
    rows = case_rows.checked(sorted((row_of(args.run_id, c, e, x, models[0]) for c, e, x in judged),
                                    key=lambda r: (order[r["case"]], r["epoch"])))
    by_id = {c["id"]: c for c in cases}
    prompt = prompt_name(turns)
    recs = build_records(
        rows, by_id, turns, epochs=args.epochs, model=models[0],
        dataset={"id": DATASET, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "subset": None,
                 "origin": "synthetic"},
        run={"id": args.run_id, "at": args.run_at, "class": "model-stage", "source": args.run_source,
             "url": args.run_url},
        subject={"release": args.subject_release, "commit": args.subject_commit},
        setting={"prompt": prompt, "driver": "paseka-engine merge-pass"}
        | ({} if args.order_seed is None else {"order_seed": args.order_seed}))
    registry = records.load_registry()
    errors = [e for r in recs for e in records.validate(r, registry)]
    if errors:
        raise InputError(f"records: {errors[0]}")
    (out / "cases.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")
    (out / "records.jsonl").write_text(records.dumps(recs), "utf-8")
    text = summary(rows, by_id, args.epochs, models[0], prompt, turns)
    (out / "summary.md").write_text(text, "utf-8")
    print(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--bin", required=True, help="the directory of paseka-garden and paseka-engine")
    p.add_argument("--out", required=True, help="the output directory")
    p.add_argument("--cases", default=str(CASES), help="the set (default: cases.jsonl beside this script)")
    p.add_argument("--check", action="store_true", help="load the gardens and check the pairs, call no model")
    p.add_argument("--epochs", type=int, default=5, help="passes over the set (default 5)")
    p.add_argument("--pass-retries", type=int, default=0,
                   help="how often a pass the gateway cut short is run again from its start (default 0)")
    p.add_argument("--order-seed", type=int,
                   help="offer the engine the pairs in the order of this seed (default: the garden's own order)")
    p.add_argument("--route", default="small", help="the night's route (default small)")
    p.add_argument("--gateway", default=f"/run/user/{os.getuid()}/qb-gateway/gateway.sock", help="the qb gateway")
    p.add_argument("--run-id")
    p.add_argument("--run-at", help="UTC YYYY-MM-DDTHH:MM:SSZ")
    p.add_argument("--run-source")
    p.add_argument("--run-url")
    p.add_argument("--subject-release", help="the paseka release of the binaries")
    p.add_argument("--subject-commit", help="the paseka commit of the binaries")
    args = p.parse_args(argv)
    if not args.check and not (args.run_id and args.run_at and args.epochs > 0):
        p.error("a run needs --run-id, --run-at and --epochs of at least 1")
    try:
        return run(args)
    except (InputError, OSError, subprocess.TimeoutExpired) as e:
        print(f"same person: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
