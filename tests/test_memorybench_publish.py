"""Pin, fetch and publish of a snapshot set (memorybench/publish.py): a synthetic set and the tag
lookup served over file://, and a fake `gh` written at test time on PATH. No network."""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "memorybench"))

import figures  # noqa: E402
import publish  # noqa: E402
import snapshots  # noqa: E402
from test_memorybench_snapshots import make_run  # noqa: E402

SHA = "0123456789abcdef" * 4
FAKE_GH = """#!{python} -I
import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
"""


def build_set(root: Path, out: Path, **dataset) -> dict:
    """A synthetic set built into `out` whose one dataset has the fields of `dataset` overridden."""
    meta = make_run(root)
    meta["datasets"]["locomo"].update(dataset)
    snapshots.build(root, meta, root / "ctx", out, "abcdef1")
    return json.loads((out / "index.json").read_text())


def run(argv: list[str]) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        publish.main(argv)
    return out.getvalue()


class SetFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.assets = cls.root / "assets"
        cls.index = build_set(cls.root / "run", cls.assets)
        cls.index_sha = snapshots.sha256_file(cls.assets / "index.json")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(dir=self.root))

    def copy_assets(self, dest: Path) -> Path:
        shutil.copytree(self.assets, dest)
        return dest


def read_pin(path: Path) -> publish.Pin:
    return publish.parse_pin(path.read_text(), str(path))


class PinTest(SetFixture):
    def write_pin(self, text: str) -> Path:
        path = self.work / "set.pin"
        path.write_text(text)
        return path

    def test_parses_one_line(self):
        pin = read_pin(self.write_pin(f"o/r t-1.2 {SHA}\n"))
        self.assertEqual(pin, publish.Pin("o/r", "t-1.2", SHA))
        self.assertEqual(pin.line(), f"o/r t-1.2 {SHA}")

    def test_rejects_malformed_pins_naming_the_file(self):
        cases = {
            "empty": "",
            "missing field": f"o/r {SHA}\n",
            "extra field": f"o/r t {SHA} x\n",
            "extra line": f"o/r t {SHA}\no/r t {SHA}\n",
            "trailing blank line": f"o/r t {SHA}\n\n",
            "double space": f"o/r  t {SHA}\n",
            "uppercase sha256": f"o/r t {SHA.upper()}\n",
            "short sha256": f"o/r t {SHA[:63]}\n",
            "repository without owner": f"r t {SHA}\n",
            "tag with a slash": f"o/r a/b {SHA}\n",
        }
        for case, text in cases.items():
            with self.subTest(case):
                path = self.write_pin(text)
                with self.assertRaises(SystemExit) as cm:
                    read_pin(path)
                self.assertIn(str(path), str(cm.exception))

    def test_checked_in_pin_names_the_checked_in_index(self):
        pin = read_pin(REPO / "snapshots" / "memorybench-2026-12-12.pin")
        index_path = REPO / "snapshots" / "memorybench-2026-12-12.json"
        index = json.loads(index_path.read_text())
        self.assertEqual(pin.index_sha256, snapshots.sha256_file(index_path))
        self.assertEqual({"repo": pin.repo, "tag": pin.tag}, index["release"])


class FetchTest(SetFixture):
    def serve(self, repo: str = "o/r", tag: str = "t") -> Path:
        """A copy of the assets at `<base>/<repo>/releases/download/<tag>/`; the release directory."""
        return self.copy_assets(self.work / "served" / repo / "releases" / "download" / tag)

    def fetch(self, pin: publish.Pin) -> Path:
        dest = self.work / "out" / "set"
        pin_path = self.work / "set.pin"
        pin_path.write_text(pin.line() + "\n")
        run(["fetch", "--pin", str(pin_path), "--dest", str(dest),
             "--base-url", (self.work / "served").as_uri()])
        return dest

    def assert_refused(self, pin: publish.Pin, *names: str) -> None:
        with self.assertRaises(SystemExit) as cm:
            self.fetch(pin)
        for name in names:
            self.assertIn(name, str(cm.exception))
        self.assertEqual(list((self.work / "out").iterdir()), [], "a refused fetch leaves nothing")

    def test_fetches_and_extracts_a_set_figures_reads(self):
        self.serve()
        dest = self.fetch(publish.Pin("o/r", "t", self.index_sha))
        self.assertEqual((dest / "index.json").read_bytes(), (self.assets / "index.json").read_bytes())
        self.assertEqual((dest / "NOTICE.md").read_bytes(), (self.assets / "NOTICE.md").read_bytes())
        self.assertEqual(sorted(p.name for p in dest.iterdir() if p.is_dir()),
                         sorted(s["name"] for s in self.index["snapshots"]))
        data = figures.load(figures.SnapshotSet(dest))
        self.assertEqual(len(data["questions"]), 6)
        self.assertEqual([p.name for p in (self.work / "out").iterdir()], ["set"])

    def test_refuses_an_index_that_is_not_the_pinned_one(self):
        self.serve()
        self.assert_refused(publish.Pin("o/r", "t", SHA), "index.json", SHA)

    def test_refuses_an_index_of_another_release(self):
        self.serve("o/other")
        self.assert_refused(publish.Pin("o/other", "t", self.index_sha), "index.json", "o/other")

    def test_refuses_a_tampered_asset(self):
        served = self.serve()
        name = self.index["snapshots"][2]["asset"]
        body = bytearray((served / name).read_bytes())
        body[-1] ^= 1
        (served / name).write_bytes(bytes(body))
        self.assert_refused(publish.Pin("o/r", "t", self.index_sha), name, "sha256")

    def test_refuses_a_longer_asset(self):
        served = self.serve()
        name = self.index["snapshots"][4]["asset"]
        (served / name).write_bytes((served / name).read_bytes() + b"x")
        self.assert_refused(publish.Pin("o/r", "t", self.index_sha), name, "bytes")

    def test_refuses_a_missing_asset(self):
        served = self.serve()
        name = self.index["snapshots"][5]["asset"]
        (served / name).unlink()
        self.assert_refused(publish.Pin("o/r", "t", self.index_sha), name)


class PinLineTest(SetFixture):
    """`fetch --pin-line` and `run-meta`: a caller's own pin line and the run meta of what it fetched."""

    def setUp(self):
        super().setUp()
        self.copy_assets(self.work / "served" / "o" / "r" / "releases" / "download" / "t")
        self.dest = self.work / "out" / "set"
        self.runs = self.work / "runs"
        self.runs.mkdir()

    def fetch(self, line: str) -> str:
        return run(["fetch", "--pin-line", line, "--dest", str(self.dest),
                    "--base-url", (self.work / "served").as_uri()])

    def test_resolves_the_run_meta_of_the_fetched_set(self):
        meta = self.runs / f"{self.index['set']}.json"
        meta.write_text("{}")
        self.fetch(f"o/r t {self.index_sha}")
        out = run(["run-meta", "--set", str(self.dest), "--runs", str(self.runs)])
        self.assertEqual(out, f"{meta}\n")

    def test_refuses_a_set_without_a_run_meta(self):
        self.fetch(f"o/r t {self.index_sha}")
        with self.assertRaises(SystemExit) as cm:
            run(["run-meta", "--set", str(self.dest), "--runs", str(self.runs)])
        self.assertIn(self.index["set"], str(cm.exception))
        self.assertIn(str(self.runs / f"{self.index['set']}.json"), str(cm.exception))

    def test_refuses_a_malformed_line_naming_the_input(self):
        cases = {
            "missing field": f"o/r {self.index_sha}",
            "two lines": f"o/r t {self.index_sha}\no/r t {self.index_sha}",
            "uppercase sha256": f"o/r t {self.index_sha.upper()}",
        }
        for case, line in cases.items():
            with self.subTest(case):
                with self.assertRaises(SystemExit) as cm:
                    self.fetch(line)
                self.assertTrue(str(cm.exception).startswith("pin-line: "), cm.exception)
                self.assertFalse((self.work / "out").exists(), "a refused line fetches nothing")


class PublishTest(SetFixture):
    def setUp(self):
        super().setUp()
        bin_dir = self.work / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text(FAKE_GH.format(python=sys.executable))
        gh.chmod(0o755)
        self.log = self.work / "gh.log"
        env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_GH_LOG": str(self.log)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.api = self.work / "api"
        self.set_tags([])

    def set_tags(self, refs: list[str]) -> None:
        """The answer of the tag lookup for tag `t` of `o/r`."""
        path = self.api / "repos" / "o" / "r" / "git" / "matching-refs" / "tags" / "t"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([{"ref": r} for r in refs]))

    def gh_calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        return [json.loads(x) for x in self.log.read_text().splitlines()]

    def publish(self, assets: Path, *extra: str) -> str:
        return run(["publish", "--assets", str(assets), "--api-url", self.api.as_uri(), *extra])

    def assert_refused(self, assets: Path, *names: str) -> None:
        with self.assertRaises(SystemExit) as cm:
            self.publish(assets)
        for name in names:
            self.assertIn(name, str(cm.exception))
        self.assertEqual(self.gh_calls(), [], "a refused publish never calls gh")

    def test_creates_the_prerelease_and_prints_the_pin(self):
        out = self.publish(self.assets)
        [create] = self.gh_calls()
        files = [str(self.assets / "index.json"), str(self.assets / "NOTICE.md")]
        files += [str(self.assets / s["asset"]) for s in self.index["snapshots"]]
        notes = create[create.index("--notes") + 1]
        self.assertEqual(create, ["release", "create", "t", "--repo", "o/r", "--prerelease", "--title", "t",
                                  "--notes", notes, *files])
        self.assertIn("locomo: CC BY-NC 4.0 (CC-BY-NC-4.0)", notes)
        self.assertEqual(out.splitlines()[-1], f"o/r t {self.index_sha}")

    def test_dry_run_prints_the_command_and_uploads_nothing(self):
        out = self.publish(self.assets, "--dry-run")
        self.assertEqual(self.gh_calls(), [])
        self.assertIn("gh release create t --repo o/r --prerelease", out)
        self.assertEqual(out.splitlines()[-1], f"o/r t {self.index_sha}")

    def test_a_tag_with_a_longer_name_is_not_the_tag(self):
        self.set_tags(["refs/tags/t2"])
        self.publish(self.assets)
        self.assertEqual(len(self.gh_calls()), 1)

    def test_refuses_a_tag_that_exists(self):
        self.set_tags(["refs/tags/t", "refs/tags/t2"])
        self.assert_refused(self.assets, "tag t exists")

    def test_refuses_a_licence_that_does_not_allow_sharing(self):
        for licence in ("CC-BY-ND-4.0", None):
            with self.subTest(licence=licence):
                case = Path(tempfile.mkdtemp(dir=self.work))
                build_set(case / "run", case / "assets", licence=licence)
                self.assert_refused(case / "assets", "locomo", repr(licence))

    def test_refuses_a_notice_that_misses_a_dataset(self):
        assets = self.copy_assets(self.work / "assets")
        notice = (assets / "NOTICE.md").read_text().replace("## LoCoMo (CC BY-NC 4.0)", "## Dialogues")
        (assets / "NOTICE.md").write_text(notice)
        index = json.loads((assets / "index.json").read_text())
        index["notice_sha256"] = snapshots.sha256_file(assets / "NOTICE.md")
        (assets / "index.json").write_text(json.dumps(index))
        self.assert_refused(assets, "NOTICE.md", "locomo")

    def test_refuses_a_notice_other_than_the_indexed_one(self):
        assets = self.copy_assets(self.work / "assets")
        with open(assets / "NOTICE.md", "a") as f:
            f.write("\n")
        self.assert_refused(assets, "NOTICE.md", "notice_sha256")

    def test_refuses_a_missing_notice(self):
        assets = self.copy_assets(self.work / "assets")
        (assets / "NOTICE.md").unlink()
        self.assert_refused(assets, "NOTICE.md", "missing")

    def test_refuses_an_asset_other_than_the_indexed_one(self):
        assets = self.copy_assets(self.work / "assets")
        name = self.index["snapshots"][1]["asset"]
        body = bytearray((assets / name).read_bytes())
        body[-1] ^= 1
        (assets / name).write_bytes(bytes(body))
        self.assert_refused(assets, name, "sha256")


if __name__ == "__main__":
    unittest.main()
