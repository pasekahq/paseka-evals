"""The raw export slice CLI (memorybench/slice_export.py) as a `--kind cli` recipe runs it: the
fixture slice's items, its cursor and limit, and malformed exports refused by file name."""

import base64
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CLI = REPO / "memorybench" / "slice_export.py"
FIXTURE = REPO / "tests" / "slice-fixture"
SLICE = FIXTURE / "slice"
SOURCES = {"slice-telegram": "telegram", "slice-voice": "voice", "slice-notes": "notes"}


def cli(slice_dir: Path, kind: str, *flags: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(CLI), str(slice_dir), kind, *flags],
                          capture_output=True, text=True, timeout=30)


def entries(slice_dir: Path, kind: str, *flags: str) -> list[dict]:
    p = cli(slice_dir, kind, *flags)
    if p.returncode:
        raise AssertionError(f"exit {p.returncode}: {p.stderr}")
    return json.loads(p.stdout)["entries"]


class FixtureItems(unittest.TestCase):
    def test_each_kind_prints_the_expected_items_in_time_order(self):
        expected = [json.loads(x) for x in (FIXTURE / "expected.jsonl").read_text().splitlines()]
        for source, kind in SOURCES.items():
            with self.subTest(kind=kind):
                want = sorted(([e["external_id"], e["at"], e["who"], e["text"]] for e in expected
                               if e["source"] == source), key=lambda w: w[1])
                got = [[e["id"], e["at"], e.get("who"), e["text"]] for e in entries(SLICE, kind)]
                self.assertEqual(got, want)

    def test_bytes_and_record_lead_back_to_the_source_record(self):
        family = json.loads((SLICE / "telegram" / "family" / "result.json").read_text())
        by_id = {m["id"]: m for m in family["messages"]}
        for e in entries(SLICE, "telegram"):
            if e["record"]["file"] != "telegram/family/result.json":
                continue
            with self.subTest(id=e["id"]):
                raw = json.loads(base64.b64decode(e["bytes"]))
                self.assertEqual(raw, {"chat": "family", "message": by_id[e["record"]["message"]]})
                self.assertEqual(e["id"], f"family/{e['record']['message']}")
        note = next(e for e in entries(SLICE, "notes") if e["id"] == "shopping")
        self.assertEqual(note["record"], {"file": "notes/shopping.md"})
        self.assertEqual(base64.b64decode(note["bytes"]), (SLICE / "notes" / "shopping.md").read_bytes())
        self.assertEqual(note["kind"], "text/markdown")


class CursorAndLimit(unittest.TestCase):
    def test_pages_of_limit_after_the_last_cursor_cover_every_item_once(self):
        whole = entries(SLICE, "telegram")
        pages, after = [], None
        while True:
            page = entries(SLICE, "telegram", "--limit", "2", *(["--after", after] if after else []))
            self.assertLessEqual(len(page), 2)
            if not page:
                break
            pages += page
            after = page[-1]["cursor"]
        self.assertEqual([e["id"] for e in pages], [e["id"] for e in whole])
        self.assertEqual(entries(SLICE, "telegram", "--after", whole[-1]["cursor"]), [])

    def test_after_a_cursor_keeps_only_later_items(self):
        voice = entries(SLICE, "voice")
        self.assertEqual([e["id"] for e in entries(SLICE, "voice", "--after", voice[0]["cursor"])],
                         [voice[1]["id"]])


class MalformedExport(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.slice = self.tmp / "slice"
        shutil.copytree(SLICE, self.slice)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def assertRefused(self, kind: str, file: str, reason: str):
        p = cli(self.slice, kind)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertEqual(p.stdout, "")
        self.assertIn(file, p.stderr)
        self.assertIn(reason, p.stderr)

    def test_telegram_export_that_is_not_json(self):
        (self.slice / "telegram" / "gleb" / "result.json").write_text('{"messages": [')
        self.assertRefused("telegram", "telegram/gleb/result.json", "not UTF-8 JSON")

    def test_telegram_message_without_its_unix_time(self):
        path = self.slice / "telegram" / "family" / "result.json"
        export = json.loads(path.read_text())
        del export["messages"][0]["date_unixtime"]
        path.write_text(json.dumps(export))
        self.assertRefused("telegram", "telegram/family/result.json: message 101", "date_unixtime")

    def test_transcript_time_without_an_offset(self):
        path = self.slice / "voice" / "v-20260303-0815.json"
        t = json.loads(path.read_text())
        t["at"] = "2026-03-03T08:15:00"
        path.write_text(json.dumps(t))
        self.assertRefused("voice", "voice/v-20260303-0815.json", "has no offset")

    def test_note_without_its_time_line(self):
        (self.slice / "notes" / "shopping.md").write_text("- молоко\n")
        self.assertRefused("notes", "notes/shopping.md", "<!-- at: RFC 3339 -->")

    def test_missing_kind_directory(self):
        shutil.rmtree(self.slice / "voice")
        self.assertRefused("voice", "voice", "no such directory")


if __name__ == "__main__":
    unittest.main()
