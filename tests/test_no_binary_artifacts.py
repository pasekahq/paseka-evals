"""The repository must not track build artifacts or other binaries.

Scorecard Binary-Artifacts: a committed .pyc (or any compiled binary) cannot be reviewed and may
differ from the source next to it. Bytecode is produced locally by running the tests; .gitignore
keeps it out, and this test fails if one is committed anyway.
"""
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Extensions Scorecard's Binary-Artifacts check flags (subset that can plausibly appear here).
BINARY_SUFFIXES = {
    ".pyc", ".pyo", ".pyd", ".so", ".dylib", ".dll", ".exe", ".o", ".a", ".lib",
    ".class", ".jar", ".war", ".whl", ".egg", ".elf", ".bin", ".wasm",
}


def tracked_files():
    return subprocess.run(
        ["git", "ls-files"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.splitlines()


class NoBinaryArtifacts(unittest.TestCase):
    def test_files_found(self):
        self.assertTrue(tracked_files(), "git ls-files found no files")

    def test_no_tracked_binaries(self):
        bad = [
            p for p in tracked_files()
            if "__pycache__/" in p or Path(p).suffix.lower() in BINARY_SUFFIXES
        ]
        self.assertEqual(bad, [], "binary artifacts are tracked; remove them with git rm --cached")

    def test_gitignore_covers_bytecode(self):
        ignored = subprocess.run(
            ["git", "check-ignore", "-q", "--no-index", "tests/__pycache__/x.cpython-312.pyc"],
            cwd=ROOT,
        )
        self.assertEqual(ignored.returncode, 0, ".gitignore must ignore __pycache__/ and *.pyc")


if __name__ == "__main__":
    unittest.main()
