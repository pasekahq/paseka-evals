"""gardener-trivia/ and the run of gardener-schema/night.py it uses: no paseka, no model, no network."""

import argparse
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for d in ("memorybench", "gardener-schema", "gardener-trivia"):
    sys.path.insert(0, str(ROOT / d))

import chats  # noqa: E402
import night  # noqa: E402
import pstack  # noqa: E402
import score  # noqa: E402

CHATS = """\
=== a1 en telegram chat-a
@2020-01-02 10:00
Ann: tea?
owner: green today
- once: wanted green tea that day
owner: I am allergic to nuts: all of them
+ health=nuts: the owner is allergic to nuts
=== b1 en telegram chat-b
@2020-01-03 10:00
owner: no nuts for me
+ health=nuts: the owner is allergic to nuts
owner: we got married in May
+ relation: the owner married in May 2020
"""


def answer(*facts):
    return json.dumps({"summary": "s", "candidates": [
        {"entity": "owner", "kind": "person", "fact": f, "message": n, "type": "state", "mine": True, "matters": m,
         "confidence": 0.9, "about": "owner"} for f, n, m in facts]})


PROMPT = """Source: telegram

Unit: chat-a-a1
[1] 2020-01-02 10:00 Ann: tea?
[2] 2020-01-02 10:01 owner: green today
[3] 2020-01-02 10:02 owner: I am allergic to nuts
Unit: chat-b-b1
[4] 2020-01-03 10:00 owner: no nuts for me
[5] 2020-01-03 10:01 owner: we got married in May"""


class Trivia(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "chats.txt").write_text(CHATS)
        self.sessions = chats.read(self.dir / "chats.txt")

    def test_a_labelled_chat_is_read(self):
        a, b = self.sessions
        self.assertEqual([(m["who"], m["text"]) for m in a["messages"]][2], ("owner", "I am allergic to nuts: all of them"))
        self.assertEqual([(i["item"], i["keep"], i["message"], i["same"]) for i in a["items"] + b["items"]],
                         [("a1.1", False, 2, None), ("a1.2", True, 3, "nuts"), ("b1.1", True, 1, "nuts"),
                          ("b1.2", True, 2, None)])

    def test_every_chat_of_the_set_has_unique_ids_and_labels_on_messages(self):
        sessions = [s for p in sorted((ROOT / "gardener-trivia" / "data").glob("*.txt")) for s in chats.read(p)]
        items = [i for s in sessions for i in s["items"]]
        self.assertEqual((len({s["id"] for s in sessions}), len({i["item"] for i in items})), (len(sessions), len(items)))
        self.assertTrue(all(0 < i["message"] <= len(s["messages"]) for s in sessions for i in s["items"]))

    def test_both_errors_are_counted_at_a_floor(self):
        text = answer(("drinks green tea", 2, 1), ("allergic to nuts", 3, 3), ("once met Ann", 1, 2))
        entry = {"request": {"body": {"messages": [{"content": [{"text": PROMPT}]}]}},
                 "answer": {"events": [{"type": "text_delta", "text": text}, {"type": "stop"}]}}
        (self.dir / "cassette.jsonl").write_text(json.dumps(entry) + "\n")
        rows = score.facts(self.dir)
        self.assertEqual([(r["session"], r["at"]) for r in rows], [("chat-a-a1", 2), ("chat-a-a1", 3), ("chat-a-a1", 1)])
        verdicts = {("chat-a-a1", f): {"items": items, "lasting": lasting} for f, items, lasting in (
            ("drinks green tea", ["a1.1"], False), ("allergic to nuts", ["a1.2"], True), ("once met Ann", [], False))}
        low, high = (score.count(self.sessions, verdicts, rows, floor) for floor in ((1, 2), (2, 2)))
        self.assertEqual((low["kept"], low["trivial"], low["trivia_items"], low["lost_items"]), (3, 2, 1, ["b1.2"]),
                         "the allergy both chats state is not lost in the second")
        self.assertEqual((high["kept"], high["trivial"], high["trivia_items"]), (2, 1, 0))


class Run(unittest.TestCase):
    def test_a_night_starts_the_engine_with_the_environment_of_its_binary(self):
        """`run` called `pstack.paseka_env` without the binary and ended in a TypeError before any night."""
        with tempfile.TemporaryDirectory() as tmp:
            sessions = Path(tmp) / "s.jsonl"
            sessions.write_text(json.dumps({"id": "1", "source": "s", "session": "a", "shape": "chat", "messages": []}) + "\n")
            args = argparse.Namespace(work=str(Path(tmp) / "w"), bin=tmp, sessions=str(sessions), every=1,
                                      concurrency=1, route="small", system="prompt.txt")
            seen = {}

            def engine(argv, env, **_):
                seen.update(argv=argv, env=env)
                return subprocess.CompletedProcess(argv, 0, "", "")

            def up(tag, *_, **__):
                (Path(pstack.cdir(tag)) / "logs").mkdir(parents=True)

            with mock.patch.multiple(pstack, up=up, down=mock.DEFAULT, put=mock.DEFAULT, C4GProxy=mock.DEFAULT,
                                     ROOT=str(Path(tmp) / "w"), BIN=tmp, config=pstack.config,
                                     proxied_config=lambda *_: ""), \
                    mock.patch.object(night.subprocess, "run", engine), \
                    mock.patch.dict(night.os.environ, {}):
                self.assertEqual(night.run(args), 0)
                self.assertEqual(pstack.C4GProxy.call_args.kwargs["system"], "prompt.txt")
        self.assertEqual(seen["argv"][0], str(Path(tmp) / "paseka-engine"))
        self.assertEqual(seen["env"]["PASEKA_NIGHT_CONCURRENCY"], "1")


if __name__ == "__main__":
    unittest.main()
