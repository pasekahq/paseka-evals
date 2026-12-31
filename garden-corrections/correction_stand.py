"""One throwaway Paseka of the eval: archive, garden with the release's embedder and the night, on a gateway of the
eval's own. It can be put away as files and opened again from them, so that every arm starts from the same garden."""

import array
import base64
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent / "memorybench")]

import pstack  # noqa: E402
from correction_model import NightGateway  # noqa: E402
from correction_set import Message, Told  # noqa: E402
from evals import InputError  # noqa: E402
from night_live import last_total  # noqa: E402
from night_replay import Stack  # noqa: E402

KEPT = ("garden.sqlite3", "memory.archive", "producer.key", "night")
DENSE_TIMEOUT_S = 120
OPEN_S = 30
FACTS = """
SELECT f.seq, f.id, f.entity, e.name AS card, f.text, f.valid_from, f.valid_to, f.superseded_at, f.superseded_by,
    f.source_kind, f.source_ref, f.observed_at, f.proof_count, f.quote,
    EXISTS (SELECT 1 FROM edge_proposal p WHERE p.fact_id = f.id AND p.takes_back = 1) AS takes_back,
    EXISTS (SELECT 1 FROM edge_proposal p WHERE p.status = 'queued' AND p.reason = 'contradiction'
            AND (p.fact_id = f.id OR p.conflicts_with = f.id)) AS disputed
FROM facts f JOIN entities e ON e.id = f.entity ORDER BY f.seq"""


class CorrectionStand:
    """`with CorrectionStand(...) as stand` starts it on a fresh store, or on the files of `begin`."""

    def __init__(self, root: Path, tag: str, bin_dir: Path, embedder: Path, owner: dict, script, live,
                 begin: Path | None = None):
        self.stack, self.tag, self.owner, self.begin = Stack(root, bin_dir, embedder), tag, owner, begin
        self.script, self.live, self.gateway = script, live, None
        self.bin = bin_dir

    def __enter__(self) -> "CorrectionStand":
        self.stack.__enter__()
        try:
            self.socket = self.stack.run / "gw.sock"
            self.gateway = NightGateway(self.socket, self.script, self.live)
            self.dir = self.stack.cdir(self.tag)
            self.dir.mkdir(parents=True, mode=0o700)
            if self.begin:
                for name in KEPT:
                    copy(self.begin / name, self.dir / name)
            self.stack.pstack(["up", self.tag, "--services", "memory", "--sources", "*"], gateway=str(self.socket))
            with open(self.dir / "paseka.toml", "a", encoding="utf-8") as f:
                f.write(f"\n[garden.owner]\nname = {json.dumps(self.owner['name'], ensure_ascii=False)}\n"
                        f"aliases = {json.dumps(self.owner['aliases'], ensure_ascii=False)}\n")
            self.up()
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise
        return self

    def __exit__(self, *exc) -> None:
        try:
            self.stack.__exit__(*exc)
        finally:
            if self.gateway:
                self.gateway.close()

    def up(self) -> None:
        self.stack.pstack(["up", self.tag], gateway=str(self.socket))
        deadline = time.monotonic() + DENSE_TIMEOUT_S
        while (health := self.garden("health", {}))["dense"] != "ready":
            if health["dense"] == "off" or time.monotonic() > deadline:
                raise InputError(f"{self.tag}: the garden's embedder is {health['dense']}: {health.get('dense_error')}")
            time.sleep(0.2)

    def service(self, name: str) -> str:
        return str(Path(pstack.rdir(self.tag, str(self.stack.run))) / f"{name}.sock")

    def garden(self, method: str, body: dict) -> dict:
        return pstack.post(self.service("garden"), method, body)

    def archive(self, method: str, body: dict) -> dict:
        return pstack.post(self.service("memory"), method, body)

    def put(self, sources: list) -> None:
        for s in sources:
            if isinstance(s, Told):
                said = self.garden("propose", {"fact": s.text, "entity": "owner", "kind": "person", "source_ref": s.ref,
                                               "source_kind": "owner", "observed_at": s.at})
                if said["status"] != "seeded":
                    raise InputError(f"{self.tag}: {s.text!r}: the garden answered {said}")
            else:
                put_message(self, s)

    def night(self, mode: str, own_corrections: bool = False) -> dict:
        """One run of `paseka-engine night`; the `total` line of its report."""
        self.gateway.mode, self.gateway.own_corrections, self.gateway.failed = mode, own_corrections, None
        self.stack.pstack(["night", self.tag], gateway=str(self.socket))
        total = last_total(self.dir / "night")
        if self.gateway.failed or total.get("error") or not total or total.get("waiting"):
            if self.live and self.live.stopped:
                self.live.stop(self.live.stopped)
            log = (self.dir / "logs" / "night.log").read_text("utf-8", "replace")[-1500:]
            raise RuntimeError(f"{self.tag}: the night failed: {self.gateway.failed or total}\n{log}")
        return total

    def settle(self) -> None:
        deadline = time.monotonic() + pstack.SETTLE_TIMEOUT_S
        while True:
            h = self.garden("health", {})
            if h["vectors_missing"] == 0 and h["reconcile"]["waiting"] == 0:
                return
            if time.monotonic() > deadline:
                raise RuntimeError(f"{self.tag}: the garden did not settle: {h}")
            time.sleep(0.1)

    # --- the store, read beside the daemon and written only while it is down ---

    @property
    def store(self) -> Path:
        return self.dir / "garden.sqlite3"

    def read(self, sql: str, args: tuple = ()) -> list[dict]:
        with closing(sqlite3.connect(f"file:{self.store}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(sql, args)]

    def facts(self) -> list[dict]:
        return self.read(FACTS)

    def vectors(self) -> dict[str, array.array]:
        out = {}
        for r in self.read("SELECT f.id, v.v FROM fact_vectors v JOIN facts f ON f.seq = v.fact"):
            out[r["id"]] = array.array("f", r["v"])
        return out

    def entities(self) -> list[dict]:
        names = {e["id"]: {**e, "names": [e["name"]]} for e in
                 self.read("SELECT id, name, kind FROM entities WHERE merged_into IS NULL")}
        for a in self.read("SELECT entity, alias FROM entity_aliases ORDER BY entity, ord"):
            if a["entity"] in names:
                names[a["entity"]]["names"].append(a["alias"])
        return list(names.values())

    def questions(self) -> list[dict]:
        """What the garden would ask its owner now: the open items of its digest and of its card checks."""
        asked = self.read("SELECT id, reason, fact_id, conflicts_with FROM edge_proposal WHERE status = 'queued'")
        cards = self.read("SELECT id, relation AS reason, fact AS fact_id, other AS conflicts_with FROM card_question "
                          "WHERE closed_at IS NULL AND proposal IS NULL")
        return [{**q, "id": f"p{q['id']}"} for q in asked] + [{**q, "id": f"c{q['id']}"} for q in cards]

    def change(self, statements: list[tuple[str, tuple]]) -> None:
        """Writes `statements` into the store with both daemons down."""
        self.stack.down(self.tag)
        with closing(sqlite3.connect(self.store)) as db, db:
            for sql, args in statements:
                db.execute(sql, args)
        self.up()

    def keep(self, dest: Path) -> None:
        """Puts the stand's files away at `dest`, with both daemons down, and leaves it down."""
        self.stack.down(self.tag)
        part = dest.with_name(dest.name + ".part")
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir(parents=True)
        for name in KEPT:
            copy(self.dir / name, part / name)
        shutil.rmtree(dest, ignore_errors=True)
        part.rename(dest)


def copy(source: Path, dest: Path) -> None:
    if source.is_dir():
        shutil.copytree(source, dest, dirs_exist_ok=True)
        os.chmod(dest, 0o700)
        return
    if source.suffix in (".sqlite3", ".archive"):
        with closing(sqlite3.connect(source)) as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    shutil.copyfile(source, dest)
    os.chmod(dest, 0o600)


def put_message(stand: CorrectionStand, m: Message) -> None:
    done = stand.archive("put", {"source": m.source, "external_id": m.external_id, "who": m.who, "at": m.at,
                                 "kind": m.kind, "text": m.text, "bytes_b64": base64.b64encode(m.raw).decode()})
    if done != {"id": m.item, "status": "stored"}:
        raise InputError(f"{m.external_id}: the archive answered {done}")


class WordsGarden:
    """The release's garden on a copy of a store without an embedder, so that its search ranks by words alone."""

    def __init__(self, bin_dir: Path, store: Path, root: Path):
        self.root, self.socket = root, str(root / "g.sock")
        root.mkdir(parents=True, mode=0o700)
        with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as a, \
                closing(sqlite3.connect(root / "garden.sqlite3")) as b:
            a.backup(b)
        for name, text in (("producer.key", os.urandom(32)), ("paseka.toml", (
                f'[inbox]\nsocket = "{root}/i.sock"\n[qb]\nsocket = "{root}/q.sock"\n[engine]\n'
                f'c6_socket = "{root}/c.sock"\n[garden]\nstore = "{root}/garden.sqlite3"\nsocket = "{self.socket}"\n'
                f'producer_key_file = "{root}/producer.key"\n[memory]\narchive = "{root}/a"\n'
                f'socket = "{root}/m.sock"\n').encode())):
            (root / name).write_bytes(text)
        for name in ("garden.sqlite3", "producer.key", "paseka.toml"):
            os.chmod(root / name, 0o600)
        self.daemon = subprocess.Popen([str(bin_dir / "paseka-garden"), "serve", "--config", str(root / "paseka.toml")],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       env={"PATH": "/usr/bin:/bin", "HOME": str(root)})

    def __enter__(self) -> "WordsGarden":
        deadline = time.monotonic() + OPEN_S
        while not os.path.exists(self.socket):
            if self.daemon.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("the garden without an embedder did not start")
            time.sleep(0.02)
        return self

    def __exit__(self, *_exc) -> None:
        self.daemon.send_signal(signal.SIGTERM)
        self.daemon.wait(timeout=30)
        shutil.rmtree(self.root)

    def nearest(self, query: str, k: int) -> list[str]:
        found = pstack.post(self.socket, "search", {"q": query, "k": k, "private": True, "no_miss": True})
        if not found.get("lexical_only", True):
            raise RuntimeError("the garden for words has an embedder")
        return [f["fact_id"] for f in found["facts"]]
