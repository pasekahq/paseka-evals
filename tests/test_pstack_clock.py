"""memorybench/pstack.py paseka_env: the pinned clock of the paseka processes (junk-nights.yml)."""
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "memorybench"))
import pstack  # noqa: E402


def elf(path: Path, *segments: int) -> Path:
    """An ELF header with program headers of the types `segments`, all the clock's check reads."""
    head = bytearray(64)
    head[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<Q", head, 32, 64)
    struct.pack_into("<HH", head, 54, 56, len(segments))
    path.write_bytes(bytes(head) + b"".join(struct.pack("<I", t).ljust(56, b"\0") for t in segments))
    return path


class PasekaEnv(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.dynamic = elf(self.dir / "dynamic", 6, 3, 1)  # PT_PHDR, PT_INTERP, PT_LOAD
        self.static = elf(self.dir / "static", 1, 2)  # PT_LOAD, PT_DYNAMIC: static-pie

    def test_a_static_binary_refuses_a_pinned_clock(self):
        with tempfile.NamedTemporaryFile() as lib:
            clock = {pstack.CLOCK_OFFSET: "-120496", pstack.FAKETIME_LIB: lib.name}
            with self.assertRaisesRegex(SystemExit, "static is statically linked"):
                pstack.paseka_env(self.static, clock)
        self.assertEqual(pstack.paseka_env(self.static, {"A": "1"}), {"A": "1"})

    def test_the_interpreter_is_dynamic_and_a_script_is_no_elf(self):
        self.assertFalse(pstack.static_elf(sys.executable))
        (self.dir / "script").write_text("#!/bin/sh\n")
        self.assertFalse(pstack.static_elf(self.dir / "script"))

    def test_no_clock_leaves_the_environment(self):
        self.assertEqual(pstack.paseka_env(self.dynamic, {"A": "1"}), {"A": "1"})

    def test_a_clock_preloads_libfaketime_at_the_offset(self):
        with tempfile.NamedTemporaryFile() as lib:
            env = pstack.paseka_env(self.dynamic, {"A": "1", pstack.CLOCK_OFFSET: "-120496", pstack.FAKETIME_LIB: lib.name})
            self.assertEqual((env["LD_PRELOAD"], env["FAKETIME"], env["A"]), (lib.name, "-120496", "1"))

    def test_a_half_or_malformed_clock_stops(self):
        with tempfile.NamedTemporaryFile() as lib:
            for env in ({pstack.CLOCK_OFFSET: "-1"}, {pstack.FAKETIME_LIB: lib.name},
                        {pstack.CLOCK_OFFSET: "-1d", pstack.FAKETIME_LIB: lib.name},
                        {pstack.CLOCK_OFFSET: "5", pstack.FAKETIME_LIB: lib.name + ".missing"}):
                with self.subTest(env=env), self.assertRaises(SystemExit):
                    pstack.paseka_env(self.dynamic, env)


if __name__ == "__main__":
    unittest.main()
