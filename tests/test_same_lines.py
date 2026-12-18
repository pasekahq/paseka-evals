"""tests/same_lines.py: a recorded cassette directory against the committed one."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import same_lines  # noqa: E402


class SameLines(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def write(self, name: str, files: dict[str, str]) -> Path:
        d = self.dir / name
        d.mkdir()
        for rel, text in files.items():
            (d / rel).write_text(text)
        return d

    def test_lines_in_another_order_and_another_left_out_key_match(self):
        recorded = self.write("r", {"a.jsonl": '{"k": 2, "ms": 5}\n{"k": 1, "ms": 7}\n'})
        committed = self.write("c", {"a.jsonl": '{"ms": 1, "k": 1}\n{"k": 2, "ms": 9}\n'})
        self.assertEqual(same_lines.main([str(recorded), str(committed), "--without", "ms"]), 0)
        self.assertEqual(same_lines.main([str(recorded), str(committed)]), 1)

    def test_another_line_another_file_or_no_committed_directory_differ(self):
        recorded = self.write("r", {"a.jsonl": '{"k": 1}\n'})
        self.assertEqual(same_lines.main([str(recorded), str(self.write("c1", {"a.jsonl": '{"k": 2}\n'}))]), 1)
        self.assertEqual(same_lines.main([str(recorded), str(self.write("c2", {"b.jsonl": '{"k": 1}\n'}))]), 1)
        self.assertEqual(same_lines.main([str(recorded), str(self.dir / "none")]), 1)


if __name__ == "__main__":
    unittest.main()
