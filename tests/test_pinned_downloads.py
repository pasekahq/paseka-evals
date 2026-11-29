"""Scripts in this repository must not run code fetched from the network unverified.

Scorecard Pinned-Dependencies (downloadThenRun): `curl ... | sh` executes whatever the server
returns at that moment. A download that is executed must be a fixed URL checked with sha256sum.
"""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIPE_TO_SHELL = re.compile(r"\b(curl|wget)\b[^|#\n]*\|\s*(sudo\s+)?(ba|z|da)?sh\b")


def shell_scripts():
    out = subprocess.run(
        ["git", "ls-files", "*.sh"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.split()
    return [ROOT / p for p in out]


class PinnedDownloads(unittest.TestCase):
    def test_scripts_found(self):
        self.assertTrue(shell_scripts(), "git ls-files found no shell scripts")

    def test_no_download_piped_to_shell(self):
        bad = []
        for path in shell_scripts():
            for n, line in enumerate(path.read_text().splitlines(), 1):
                if not line.lstrip().startswith("#") and PIPE_TO_SHELL.search(line):
                    bad.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()}")
        self.assertEqual(bad, [], "download piped to a shell, pin it by sha256 instead")

    def test_rustup_init_is_hash_checked(self):
        for path in shell_scripts():
            text = path.read_text()
            if "rustup-init" not in text:
                continue
            with self.subTest(script=str(path.relative_to(ROOT))):
                self.assertRegex(text, r"static\.rust-lang\.org/rustup/archive/\d+\.\d+\.\d+/")
                self.assertRegex(text, r"RUSTUP_INIT_SHA256=[0-9a-f]{64}\b")
                self.assertIn("sha256sum -c", text)


if __name__ == "__main__":
    unittest.main()
