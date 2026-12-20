"""memorybench/pstack.py paseka_env: the pinned clock of the paseka processes (junk-nights.yml)."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "memorybench"))
import pstack  # noqa: E402


class PasekaEnv(unittest.TestCase):
    def test_no_clock_leaves_the_environment(self):
        self.assertEqual(pstack.paseka_env({"A": "1"}), {"A": "1"})

    def test_a_clock_preloads_libfaketime_at_the_offset(self):
        with tempfile.NamedTemporaryFile() as lib:
            env = pstack.paseka_env({"A": "1", pstack.CLOCK_OFFSET: "-120496", pstack.FAKETIME_LIB: lib.name})
            self.assertEqual((env["LD_PRELOAD"], env["FAKETIME"], env["A"]), (lib.name, "-120496", "1"))

    def test_a_half_or_malformed_clock_stops(self):
        with tempfile.NamedTemporaryFile() as lib:
            for env in ({pstack.CLOCK_OFFSET: "-1"}, {pstack.FAKETIME_LIB: lib.name},
                        {pstack.CLOCK_OFFSET: "-1d", pstack.FAKETIME_LIB: lib.name},
                        {pstack.CLOCK_OFFSET: "5", pstack.FAKETIME_LIB: lib.name + ".missing"}):
                with self.subTest(env=env), self.assertRaises(SystemExit):
                    pstack.paseka_env(env)


if __name__ == "__main__":
    unittest.main()
