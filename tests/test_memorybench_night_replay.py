"""S2 replayed from S1 and the night cassette (memorybench/night_replay.py) through `pstack.py night
--replay`, against fake paseka binaries written at test time, and the figures of the replayed set:
no paseka, no model, no network."""

import contextlib
import io
import json
import os
import shutil
import sqlite3
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TESTS = REPO / "tests"
sys.path.insert(0, str(REPO / "memorybench"))
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(TESTS))

import figures  # noqa: E402
import night_live  # noqa: E402
import night_replay  # noqa: E402
from evals import c4g_proxy, records  # noqa: E402
from test_c4g_proxy import ROUTE, STOP, StubGateway, answer_by_text, short_dir  # noqa: E402

VERSION = "paseka-garden v9.9.9-0-gabcdef12"
DAY = 86400
T0 = 1780000000
SYSTEM = "You extract facts."

# Every fake records the qb socket of the config it reads into seen.jsonl beside it.
SERVE = '''#!{python}
import json, os, socketserver, sqlite3, sys, tomllib
from http.server import BaseHTTPRequestHandler
from pathlib import Path
NAME = {name!r}
if sys.argv[1:] == ["--version"]:
    print({version!r})
    sys.exit(0)
cfg = tomllib.load(open(sys.argv[3], "rb"))
with open(Path(__file__).parent / "seen.jsonl", "a") as f:
    f.write(json.dumps({{"bin": NAME, "qb": cfg["qb"]["socket"]}}) + "\\n")
if NAME == "garden":
    con = sqlite3.connect(cfg["garden"]["store"])
    con.execute("CREATE TABLE IF NOT EXISTS facts (seq INTEGER PRIMARY KEY, valid_from REAL, source_ref TEXT, "
                "observed_at REAL, superseded_at REAL)")
    con.commit()


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["content-length"]))
        data = json.dumps({{"version": {version!r}, "dense": "ready", "vectors_missing": 0,
                           "reconcile": {{"waiting": 0}}}}).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


socketserver.UnixStreamServer(cfg[NAME]["socket"], H).serve_forever()
'''

# A night: the first asks one turn per archive entry and writes a fact citing it (dated two days
# after the turn when its text says "next week"), the next asks one judge turn, later ones nothing.
ENGINE = '''#!{python}
import http.client, json, socket, sqlite3, sys, time, os, tomllib
from pathlib import Path
cfg = tomllib.load(open(sys.argv[sys.argv.index("--config") + 1], "rb"))
sock = cfg["qb"]["socket"]
with open(Path(__file__).parent / "seen.jsonl", "a") as f:
    f.write(json.dumps({{"bin": "engine", "qb": sock}}) + "\\n")
state = Path(cfg["night"]["state"])
progress = state / "progress.json"
done = json.loads(progress.read_text()) if progress.exists() else []
run = f"{{time.time_ns()}}-{{os.getpid()}}"
calls = 0


class C(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(sock)


def ask(text):
    global calls
    calls += 1
    body = {{"route": "small", "system": {system!r}, "max_tokens": 64, "session_key": "night-" + run,
            "request_id": f"night-{{run}}-{{calls}}",
            "messages": [{{"role": "user", "content": [{{"type": "text", "text": text}}]}}]}}
    c = C("localhost", timeout=5)
    c.request("POST", "/v1/model/turn", json.dumps(body), {{"content-type": "application/json"}})
    r = c.getresponse()
    events = [json.loads(x) for x in r.read().splitlines() if x] if r.status == 200 else []
    c.close()
    return bool(events) and events[-1]["type"] == "stop"


garden = sqlite3.connect(cfg["garden"]["store"])
entries = sqlite3.connect(cfg["memory"]["archive"]).execute(
    "SELECT id, who, at, text FROM entries ORDER BY rowid").fetchall()
ok, stage = True, None
if "extract" not in done:
    stage = "extract"
    for aid, who, at, text in entries:
        if not ask(f"{{who}}: {{text}}"):
            ok = False
            break
        garden.execute("INSERT INTO facts (valid_from, source_ref, observed_at) VALUES (?, ?, ?)",
                       (at + (2 * 86400 if "next week" in text else 0), "archive:" + aid, at))
elif "judge" not in done:
    stage = "judge"
    ok = ask(f"judge {{len(entries)}} facts")
if ok and stage:
    garden.commit()
    progress.write_text(json.dumps(done + [stage]))
(state / "runs").mkdir(exist_ok=True)
with open(state / "runs" / f"{{run}}.jsonl", "w") as f:
    f.write(json.dumps({{"type": "total", "calls": calls, "accepted": len(entries) if stage == "extract" and ok else 0,
                        "given_up": 0, "waiting": 0 if ok else 1, "tokens_in": 100 * calls,
                        "tokens_out": 10 * calls, "usd": 0.01 * calls}}) + "\\n")
print(f"night: waiting {{0 if ok else 1}}", file=sys.stderr)
if stage == "judge" and (Path(__file__).parent / "fail-judge").exists():
    sys.exit(1)
sys.exit(0 if ok else 1)
'''

TURNS = [("user", "Ada Example moved to Sample Town."), ("assistant", "Noted."),
         ("user", "Ada starts at the Example Archive next week.")]


def asked(turns: list[tuple[str, str]]) -> list[str]:
    """The texts the fake engine asks over its nights for `turns`."""
    return [f"{who}: {text}" for who, text in turns] + [f"judge {len(turns)} facts"]


def cassette_lines(texts: list[str]) -> str:
    out = []
    for text in texts:
        body = {"route": "small", "system": SYSTEM, "max_tokens": 64,
                "messages": [{"role": "user", "content": [{"type": "text", "text": text}]}]}
        request = c4g_proxy.normalize("POST", "/v1/model/turn", json.dumps(body).encode())
        out.append(json.dumps({"key": c4g_proxy.key_of(request), "request": request,
                               "answer": {"status": 200, "events": [ROUTE, {"type": "text_delta", "text": "{}"},
                                                                    STOP]}}))
    return "".join(line + "\n" for line in out)


class NightReplay(unittest.TestCase):
    def setUp(self):
        self.dir = short_dir()
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        for name in ("garden", "memory"):
            p = self.bin / f"paseka-{name}"
            p.write_text(SERVE.format(python=sys.executable, name=name, version=VERSION))
            p.chmod(0o755)
        engine = self.bin / "paseka-engine"
        engine.write_text(ENGINE.format(python=sys.executable, system=SYSTEM))
        engine.chmod(0o755)
        (self.bin / "paseka-garden-embed").write_text("embed\n")
        self.model = self.dir / "e5.paseka-infer"
        self.model.write_text("weights\n")
        # a live gateway in the environment, which the replay must never reach
        self.gateway = StubGateway(str(self.dir / "gw.sock"), answer_by_text)
        self.saved_env = os.environ.get("PSTACK_GATEWAY")
        os.environ["PSTACK_GATEWAY"] = str(self.dir / "gw.sock")

    def tearDown(self):
        self.gateway.close()
        if self.saved_env is None:
            os.environ.pop("PSTACK_GATEWAY")
        else:
            os.environ["PSTACK_GATEWAY"] = self.saved_env
        shutil.rmtree(self.dir)

    def make_set(self, containers: dict[str, list[tuple[str, str]]], cassettes: dict[str, str]) -> Path:
        """A set of S0, S1 (each container's turns), S2 (`cassettes` by container) and an S3."""
        d = self.dir / "set"
        names = {"S0": "bench-sources-data-x-s1", "S1": "bench-archive-v1-x-s1", "S2": "bench-garden-v1-x-s1",
                 "S3": "bench-search-v1-x-s1"}
        s0, s1, s2 = (d / names[s] for s in ("S0", "S1", "S2"))
        s0.mkdir(parents=True)
        (s0 / "sources.json").write_text(json.dumps({"datasets": {"people": {
            "id": "people", "sha256": "a" * 64, "origin": "synthetic"}}}))
        with open(s0 / "questions.jsonl", "w") as f:
            for tag in containers:
                f.write(json.dumps({"run": "r", "dataset": "people", "subset": "s", "questionId": f"{tag}-q1",
                                    "type": "single-hop", "container": tag, "question": "q", "answer": "a",
                                    "evidence": ["s1/m1"]}) + "\n")
        for tag, turns in containers.items():
            (s1 / "containers" / tag).mkdir(parents=True)
            con = sqlite3.connect(s1 / "containers" / tag / "memory.archive")
            con.execute("CREATE TABLE entries (external_id TEXT, id TEXT, who TEXT, at REAL, text TEXT)")
            con.executemany("INSERT INTO entries VALUES (?, ?, ?, ?, ?)",
                            [(f"s1/m{n}", f"{n:064x}", who, T0 + n * DAY, text)
                             for n, (who, text) in enumerate(turns, 1)])
            con.commit()
            con.close()
            (s2 / "containers" / tag / "night").mkdir(parents=True)
            if tag in cassettes:
                (s2 / "containers" / tag / "night" / "cassette.jsonl").write_text(cassettes[tag])
        (s2 / "snapshot.json").write_text(json.dumps({"name": names["S2"], "model": "model-small",
                                                      "subject": {"release": "v1", "commit": None}}))
        (d / names["S3"]).mkdir()
        kinds = {"S0": "bench-sources", "S1": "bench-archive", "S2": "bench-garden", "S3": "bench-search"}
        (d / "index.json").write_text(json.dumps({"set": "x", "snapshots": [
            {"stage": s, "kind": kinds[s], "name": names[s]} for s in kinds]}))
        return d

    def replay(self, set_dir: Path) -> tuple[int, list[str]]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = night_replay.main(["--set", str(set_dir), "--bin", str(self.bin), "--model", str(self.model),
                                      "--out", str(self.dir / "out")])
        return code, out.getvalue().splitlines()

    def outcome(self, tag: str) -> dict:
        return json.loads((self.dir / "out" / "outcomes" / f"{tag}.json").read_text())

    def seen(self) -> list[dict]:
        p = self.bin / "seen.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def test_every_container_replayed_exits_0_with_the_replayed_s2_set(self):
        set_dir = self.make_set({"c-a": TURNS}, {"c-a": cassette_lines(asked(TURNS))})
        code, lines = self.replay(set_dir)
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"^replayed: 1 container\(s\), 0 misses; bench-garden-v9\.9\.9-abcdef12-")
        a = self.outcome("c-a")
        self.assertEqual((a["outcome"], a["recorded"], a["served"], len(a["nights"])), ("replayed", 4, 4, 2))
        out = self.dir / "out"
        index = json.loads((out / "index.json").read_text())
        self.assertEqual([s["stage"] for s in index["snapshots"]], ["S0", "S1", "S2"])
        name = index["snapshots"][2]["name"]
        snap = json.loads((out / name / "snapshot.json").read_text())
        cassette = set_dir / "bench-garden-v1-x-s1" / "containers" / "c-a" / "night" / "cassette.jsonl"
        self.assertEqual(snap["kind"], "bench-garden")
        self.assertIs(snap["replay"], True)
        self.assertEqual(snap["parent"], "bench-archive-v1-x-s1")
        self.assertEqual(snap["cassette"]["c-a"], night_replay.sha256_file(cassette))
        self.assertEqual(snap["subject"], {"release": "v9.9.9", "commit": "abcdef12"})
        self.assertEqual(snap["binaries"]["version"], VERSION)
        self.assertEqual(snap["binaries"]["paseka-engine"], night_replay.sha256_file(self.bin / "paseka-engine"))
        self.assertEqual(snap["model"], "model-small")
        self.assertIsNone(snap["cost"])
        garden = out / name / "containers" / "c-a"
        self.assertEqual(sqlite3.connect(garden / "garden.sqlite3").execute("SELECT count(*) FROM facts").fetchone(),
                         (3,))
        self.assertEqual((garden / "night" / "cassette.jsonl").read_bytes(), cassette.read_bytes())

    def test_every_config_of_the_replay_names_the_proxy_socket_and_no_gateway(self):
        set_dir = self.make_set({"c-a": TURNS}, {"c-a": cassette_lines(asked(TURNS))})
        self.assertEqual(self.replay(set_dir)[0], 0)
        seen = self.seen()
        self.assertEqual(sorted({s["bin"] for s in seen}), ["engine", "garden", "memory"])
        sockets = {s["qb"] for s in seen}
        self.assertEqual(len(sockets), 1)
        self.assertEqual(Path(sockets.pop()).name, "c4g.sock")
        self.assertEqual(self.gateway.seen, [])

    def test_failed_engine_after_last_answer_writes_no_set(self):
        set_dir = self.make_set({"c-a": TURNS}, {"c-a": cassette_lines(asked(TURNS))})
        (self.bin / "fail-judge").touch()
        with self.assertRaisesRegex(SystemExit, "container c-a: paseka-engine exited 1"):
            self.replay(set_dir)
        self.assertFalse((self.dir / "out").exists())
        self.assertEqual(self.gateway.seen, [])

    def test_a_miss_exits_3_with_the_misses_and_writes_no_set(self):
        changed = [TURNS[0], ("assistant", "Noted, thanks.")] + TURNS[2:]
        set_dir = self.make_set({"c-a": changed, "c-b": TURNS}, {"c-a": cassette_lines(asked(TURNS))})
        code, lines = self.replay(set_dir)
        self.assertEqual(code, night_replay.EXIT_MODEL_STAGE)
        self.assertEqual(lines, [f"model-stage needed: 2 container(s) of 2 (1 miss, 1 no-cassette); "
                                 f"outcomes in {self.dir / 'out' / 'outcomes'}"])
        a = self.outcome("c-a")
        self.assertEqual((a["outcome"], a["misses"]), ("miss", 1))
        miss = json.loads((self.dir / "out" / "outcomes" / a["misses_file"]).read_text())
        self.assertIn("+body.messages[0].content[0].text | assistant: Noted, thanks.", miss["diff"])
        self.assertEqual(self.outcome("c-b")["outcome"], "no-cassette")
        self.assertEqual(sorted(p.name for p in (self.dir / "out").iterdir()), ["outcomes"])
        self.assertEqual(self.gateway.seen, [])

    def test_no_cassette_exits_3_without_starting_a_stack(self):
        set_dir = self.make_set({"c-a": TURNS, "c-b": TURNS}, {})
        code, lines = self.replay(set_dir)
        self.assertEqual(code, night_replay.EXIT_MODEL_STAGE)
        self.assertEqual(lines, [f"model-stage needed: 2 container(s) of 2 (0 miss, 2 no-cassette); "
                                 f"outcomes in {self.dir / 'out' / 'outcomes'}"])
        self.assertEqual([self.outcome(t)["outcome"] for t in ("c-a", "c-b")], ["no-cassette", "no-cassette"])
        self.assertEqual(self.seen(), [])

    def test_figures_refuse_a_meta_that_names_another_model_than_the_garden_was_grown_by(self):
        set_dir = self.make_set({"c-a": TURNS}, {"c-a": cassette_lines(asked(TURNS))})
        meta = self.dir / "meta.json"
        meta.write_text(json.dumps({"run": {"id": "rec", "at": "2026-01-01T00:00:00Z", "class": "ci",
                                            "source": None, "url": None}, "models": {"night": "model-other"},
                                    "embedder": {"id": "e5-small"}, "search_setting": {"k": 30}}))
        self.assertEqual(self.replay(set_dir)[0], 0)
        with self.assertRaises(SystemExit) as refused:
            figures.main(["--set", str(self.dir / "out"), "--meta", str(meta), "--out", str(self.dir / "r.jsonl"),
                          "--run-id", "x", "--run-class", "replay", "--run-at", "2026-01-02T00:00:00Z"])
        self.assertIn("grown by model-small", str(refused.exception))

    def live(self, set_dir: Path, *extra: str) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return night_live.main(["--set", str(set_dir), "--bin", str(self.bin), "--model", str(self.model),
                                    "--route", "small", "--out", str(self.dir / "live"), "--gateway",
                                    str(self.dir / "gw.sock"), *extra])

    def test_a_live_night_names_the_model_that_answered_and_figures_read_its_set(self):
        def answer(body: dict):
            status, events = answer_by_text(body)
            return status, [{**e, "model": "model-new"} if e.get("type") == "stop" else e for e in events]

        self.gateway.close()
        (self.dir / "gw.sock").unlink(missing_ok=True)
        self.gateway = StubGateway(str(self.dir / "gw.sock"), answer)
        set_dir = self.make_set({"c-a": TURNS}, {})
        meta = self.dir / "meta.json"
        meta.write_text(json.dumps({"run": {"id": "rec", "at": "2026-01-01T00:00:00Z", "class": "ci", "source": None,
                                            "url": None}, "models": {"night": "model-small"},
                                    "embedder": {"id": "e5-small"}, "search_setting": {"k": 30}}))
        self.assertEqual(self.live(set_dir, "--meta", str(meta), "--run-id", "live-1"), 0)
        out, recs = self.dir / "live", self.dir / "r.jsonl"
        with contextlib.redirect_stdout(io.StringIO()):
            figures.main(["--set", str(out), "--meta", str(out / "meta.json"), "--out", str(recs), "--input-stage", "S1"])
        got = [json.loads(x) for x in recs.read_text().splitlines()]
        self.assertEqual({(r["models"]["night"], r["run"]["id"], r["run"]["class"]) for r in got},
                         {("model-new", "live-1", "model-stage")})
        self.assertIn("cost.tokens_in", {r["metric"] for r in got})

    def test_figures_of_the_replayed_set_run_under_a_replay_run(self):
        set_dir = self.make_set({"c-a": TURNS}, {"c-a": cassette_lines(asked(TURNS))})
        self.assertEqual(self.replay(set_dir)[0], 0)
        meta = self.dir / "meta.json"
        meta.write_text(json.dumps({"run": {"id": "rec", "at": "2026-01-01T00:00:00Z", "class": "ci",
                                            "source": None, "url": None},
                                    "models": {"night": "model-small"}, "embedder": {"id": "e5-small"},
                                    "search_setting": {"k": 30}}))
        recs = self.dir / "records.jsonl"
        base = ["--set", str(self.dir / "out"), "--meta", str(meta), "--out", str(recs)]
        with self.assertRaises(SystemExit) as refused, contextlib.redirect_stdout(io.StringIO()):
            figures.main(base)
        self.assertIn("run of class replay", str(refused.exception))
        with contextlib.redirect_stdout(io.StringIO()):
            figures.main(base + ["--run-id", "replay-1", "--run-class", "replay", "--run-at", "2026-01-02T00:00:00Z"])
        got = [json.loads(x) for x in recs.read_text().splitlines()]
        status = {r["metric"]: r["status"] for r in got}
        self.assertEqual(status, {"gardener.evidence_coverage": "harness-only",
                                  "gardener.fact_date_wrong_share": "measured",
                                  "gardener.accepted_facts": "harness-only",
                                  "gardener.stalled_sessions": "harness-only"})
        wrong = next(r for r in got if r["metric"] == "gardener.fact_date_wrong_share")
        self.assertEqual((wrong["value"], wrong["n"]), (round(1 / 3, 6), 3))
        self.assertEqual({(r["run"]["id"], r["run"]["class"]) for r in got}, {("replay-1", "replay")})
        self.assertEqual({r["dataset"]["origin"] for r in got}, {"synthetic"})
        self.assertEqual(records.validate_files([str(recs)], records.load_registry()), [])


if __name__ == "__main__":
    unittest.main()
