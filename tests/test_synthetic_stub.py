"""The stub gateway of memorybench/synthetic.py reads the night's prompt of v0.1.3 and of v0.1.4: no
paseka, no model, no network."""

import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "memorybench"))

import synthetic  # noqa: E402

UNITS = """Source: bench
Group: chat:bench:people-a
First-hand: yes
Units: 2 short units of the group, each opened by its line `Unit: ...`

Unit: people-a-s1
[1] 2026-03-02 09:00 user: My friend Ada Example moved to Sample Town on 14 February.
[2] 2026-03-02 09:00 assistant: Noted. Does she still work at the Harbour Library?

Unit: people-a-s2
[3] 2026-04-10 18:00 user: Ada Example moved again: she has lived in Example City since 1 April.
"""
SESSION = """Session: people-a-s2
Time (UTC): 2026-04-10 18:00 to 2026-04-10 18:01

[1] user: Ada Example moved again: she has lived in Example City since 1 April.
"""


class Stub(synthetic.StubGateway):
    def serve(self, path):
        """No socket: only its answers are read."""


def ask(system: str, prompt: str) -> dict | str | None:
    stub = Stub("", json.loads(synthetic.CORPUS.read_text()))
    return stub.answer({"system": system, "messages": [{"content": [{"type": "text", "text": prompt}]}]})


class Extraction(unittest.TestCase):
    def test_packed_units_are_answered_by_the_line_numbers_of_the_whole_input(self):
        got = ask("You sort a personal archive into a personal knowledge garden", UNITS)["candidates"]
        self.assertEqual([(c["message"], c["fact"]) for c in got],
                         [(1, "Ada Example lives in Sample Town."), (3, "Ada Example lives in Example City.")])
        for c in got:
            self.assertEqual((c["mine"], c["matters"], c["close"]), (True, 3, True))

    def test_the_session_prompt_of_v0_1_3_gets_only_the_keys_its_reader_knows(self):
        (c,) = ask("You sort the history of a personal assistant", SESSION)["candidates"]
        self.assertEqual((c["message"], c["fact"]), (1, "Ada Example lives in Example City."))
        self.assertFalse({"mine", "matters", "close"} & set(c))

    def test_a_prompt_it_does_not_know_gets_no_answer(self):
        self.assertIsNone(ask("You do something new", UNITS))


if __name__ == "__main__":
    unittest.main()
