"""memorybench/junk.py over the committed two-day fixture: its cassette replays to the committed
files, a record against the stub gateway writes the same cassette, the files pass the slice
parsers, the cost records match the recorded usage, a changed prompt misses, and the ledger and
render checks refuse what breaks them. No network, no model."""

import json
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "memorybench"))
sys.path.insert(0, str(REPO))

import junk  # noqa: E402
import junk_stub  # noqa: E402
import slice_export  # noqa: E402
import slice_google  # noqa: E402
from evals import records  # noqa: E402

OUT = junk_stub.OUT
WORLD = json.loads((REPO / "synth" / "world.json").read_text("utf-8"))
START = date(2026, 11, 16)


def tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def slice_files(root: Path) -> dict[str, bytes]:
    """The files a replay reproduces: the slice, the ledger and the side file."""
    return {k: v for k, v in tree(root).items() if k not in ("meta.json", "metrics.jsonl")}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="junk-test-"))
        self.addCleanup(shutil.rmtree, self.dir)

    def test_replay_of_the_committed_cassette_writes_the_committed_files(self):
        p = junk_stub.run(self.dir / "out", junk_stub.CASSETTE, "--replay")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(slice_files(self.dir / "out"), slice_files(OUT))
        meta = json.loads((self.dir / "out" / "meta.json").read_text("utf-8"))
        self.assertEqual(meta["run"]["class"], "replay")
        self.assertEqual(meta["models"], {"plan": "synthetic-stub", "render": "synthetic-stub"})

    def test_a_record_against_the_stub_writes_the_committed_cassette_and_files(self):
        cassette = self.dir / "cassette.jsonl"
        p = junk_stub.record(self.dir / "out", cassette)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(cassette.read_bytes(), junk_stub.CASSETTE.read_bytes())
        self.assertEqual(tree(self.dir / "out"), tree(OUT))

    def test_a_changed_prompt_is_a_replay_miss_that_exits_3(self):
        prompts = self.dir / "prompts"
        shutil.copytree(junk.PROMPTS, prompts)
        with open(prompts / "render.md", "a") as f:
            f.write("Write more spam.\n")
        p = junk_stub.run(self.dir / "out", junk_stub.CASSETTE, "--replay", prompts=prompts)
        self.assertEqual(p.returncode, 3)
        self.assertIn("miss", p.stderr)
        self.assertIn("Write more spam.", p.stderr)
        self.assertFalse((self.dir / "out").exists())


class SliceParsers(unittest.TestCase):
    def test_every_item_of_the_side_file_is_an_item_of_the_parsers(self):
        root = OUT / "slice"
        carries = [json.loads(x) for x in (OUT / "carries.jsonl").read_text("utf-8").splitlines()]

        def ids(source):
            return sorted(c["external_id"] for c in carries if c["source"] == source)

        for kind in slice_export.KINDS:
            with self.subTest(kind=kind):
                self.assertEqual(sorted(e["id"] for e in slice_export.export(root, kind)["entries"]), ids(kind))
        self.assertEqual(sorted(m["id"] for m in slice_google.messages(root)), ids("mail"))
        versions = sorted((c["external_id"], c["updated"]) for c in carries if c["source"] == "calendar")
        self.assertEqual(sorted((e["id"], e["updated"]) for e in slice_google.changes(root)), versions)

    def test_every_ledger_fact_is_carried_and_a_mistake_is_corrected_later(self):
        ledger = [json.loads(x) for x in (OUT / "ledger.jsonl").read_text("utf-8").splitlines()]
        carries = [json.loads(x) for x in (OUT / "carries.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual({f["id"] for f in ledger}, {fid for c in carries for fid in c["facts"]})
        self.assertEqual([fid for c in carries for fid in c["mistakes"]], ["f004"])
        self.assertEqual([f["supersedes"] for f in ledger if "supersedes" in f], ["f001"])


class CostRecords(unittest.TestCase):
    def test_the_records_validate_and_sum_the_recorded_usage_per_stage(self):
        self.assertEqual(records.validate_files([str(OUT / "metrics.jsonl")], records.load_registry()), [])
        usage = {"plan": [0, 0], "render": [0, 0]}
        for line in junk_stub.CASSETTE.read_text("utf-8").splitlines():
            entry = json.loads(line)
            user = json.loads(entry["request"]["body"]["messages"][0]["content"][0]["text"])
            stage = "render" if "day" in user else "plan"
            (u,) = [e["usage"] for e in entry["answer"]["events"] if e["type"] == "usage"]
            usage[stage][0] += u["input"] + u["cache_read"] + u["cache_write"]
            usage[stage][1] += u["output"]
        got = {}
        for r in (json.loads(x) for x in (OUT / "metrics.jsonl").read_text("utf-8").splitlines()):
            got.setdefault(r["slice"]["part"], {})[r["metric"]] = r["value"]
        for stage, (tokens_in, tokens_out) in usage.items():
            with self.subTest(stage=stage):
                self.assertEqual(got[stage]["cost.tokens_in"], tokens_in)
                self.assertEqual(got[stage]["cost.tokens_out"], tokens_out)
                self.assertAlmostEqual(got[stage]["cost.usd_api_equiv"], (tokens_in * 1.0 + tokens_out * 5.0) / 1e6)


def fact(**over) -> dict:
    f = {"id": "f001", "day": "2026-11-16", "valid_from": "2026-11-16", "people": ["artem"], "places": ["flat_bg"],
         "projects": ["dockside"], "lang": "ru", "text": "факт"}
    f.update(over)
    return f


class LedgerCheck(unittest.TestCase):
    def check(self, *facts):
        return junk.check_ledger(WORLD, START, 2, {"facts": list(facts)})

    def test_a_ledger_of_world_ids_inside_the_window_passes_in_day_order(self):
        got = self.check(fact(id="f002", day="2026-11-17", supersedes="f001"), fact(valid_until="2026-11-17"))
        self.assertEqual([f["id"] for f in got], ["f001", "f002"])

    def test_an_unknown_person_place_or_project_is_refused(self):
        for kind, value in (("people", "boris"), ("places", "flat_paris"), ("projects", "moonshot")):
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(junk.CheckError, f"{kind} {value} not in the world"):
                    self.check(fact(**{kind: [value]}))

    def test_a_fact_dated_outside_the_window_is_refused(self):
        for day in ("2026-11-15", "2026-11-18"):
            with self.subTest(day=day):
                with self.assertRaisesRegex(junk.CheckError, "outside the window"):
                    self.check(fact(day=day))


class RenderCheck(unittest.TestCase):
    def add(self, **over) -> None:
        answer = {"names": [], "chats": {"family": {"name": "Семья", "type": "private_group"}},
                  "telegram": [{"chat": "family", "time": "08:00", "from": "Артём Ковалёв", "text": "привет", "facts": []}]}
        answer["telegram"][0].update(over)
        answer["telegram"][0] = {k: v for k, v in answer["telegram"][0].items() if v is not None}
        junk.Slice(WORLD, junk.check_ledger(WORLD, START, 1, {"facts": [fact()]})).add_day("2026-11-16", answer)

    def test_a_message_from_a_world_person_passes(self):
        self.add()

    def test_a_telegram_message_without_from_or_without_text_and_sticker_is_refused(self):
        for over, error in (({"from": None}, "no name"), ({"text": None}, "no text")):
            with self.subTest(over=over):
                with self.assertRaisesRegex(junk.CheckError, error):
                    self.add(**over)

    def test_a_name_neither_in_the_world_nor_declared_is_refused(self):
        with self.assertRaisesRegex(junk.CheckError, "neither in the world nor in names"):
            self.add(**{"from": "Борис Бритва"})

    def test_a_link_outside_the_reserved_domains_is_refused(self):
        with self.assertRaisesRegex(junk.CheckError, "not on a .example or .test domain"):
            self.add(text="смотри https://shop.com/sale")


if __name__ == "__main__":
    unittest.main()
