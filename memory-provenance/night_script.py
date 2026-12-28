"""The scripted answers to the prompts of a night, which come in no fixed order: one for each kind of prompt."""

import json
import re
from collections.abc import Iterable, Mapping

OWNER = {"entity": "Vera Example", "kind": "person", "confidence": 0.9, "about": "owner"}
MESSAGE = re.compile(r"\[(\d+)\] ")
GROUP = re.compile(r"^#(\d+) ", re.MULTILINE)


def records(prompt: str) -> list[dict]:
    return [json.loads(line) for line in prompt.splitlines() if line.startswith("{")]


class NightScript:
    """A model for one night over the garden records `kept` and the owner's messages `said`, each with the fact to take
    from it, or None. It keeps every record as it was written and finds nothing to merge, replace or dispute."""

    def __init__(self, kept: Iterable[str], said: Mapping[str, str | None]):
        self.kept, self.said = set(kept), said
        self.unread = self.kept | said.keys()
        # By the words a system prompt of paseka's night opens with.
        self.kinds = {
            "You take stock of a personal archive": self.label,
            "You sort notes into": self.sort_notes,
            "You sort a personal archive into": self.sort_dialogue,
            "You check new facts": lambda prompt: json.dumps(
                {"items": [{"ref": r["new"]["ref"], "verdicts": []} for r in records(prompt) if "new" in r]}),
            "You check whether two entities": lambda prompt: json.dumps(
                {"items": [{"pair": r["pair"]["id"], "decision": "unsure", "reason": "only the name matches"}
                           for r in records(prompt) if "pair" in r]}),
            "You check one person's card": lambda _: json.dumps({"findings": []}),
            "You write short summaries of people": self.summarise,
            # Asked only when the night starts on the day after the dialogue.
            "You write the summary of one past day": lambda _: json.dumps(
                {"text": "A talk with the assistant.", "events": [], "people": []}),
        }

    def problems(self) -> list[str]:
        """What the night should have shown the model and did not."""
        return [f"the night did not read {text!r}" for text in sorted(self.unread)]

    def label(self, prompt: str) -> str:
        return json.dumps({"groups": [{"g": int(n), "what": "talks with the assistant", "kind": "bot_dialogue",
                                       "personal": 3, "primary": 3, "owner": 2, "lasting": 3}
                                      for n in GROUP.findall(prompt)]})

    def sort_notes(self, prompt: str) -> str:
        found = []
        for record in records(prompt):
            if record["text"] not in self.kept:
                raise ValueError(f"no agent has kept {record['text']!r}")
            self.unread.discard(record["text"])
            found.append({"ref": record["ref"], "candidates": [OWNER | {"fact": record["text"]}]})
        return json.dumps({"records": found})

    def sort_dialogue(self, prompt: str) -> str:
        found = []
        for line in prompt.splitlines():
            if not (number := MESSAGE.match(line)):
                continue
            for message, fact in self.said.items():
                if line.endswith(f" {message}"):
                    self.unread.discard(message)
                    if fact:
                        found.append(OWNER | {"fact": fact, "message": int(number[1]), "type": "preference",
                                              "mine": True, "matters": 3})
        return json.dumps({"summary": "The owner talks with the assistant about lists.", "candidates": found})

    def summarise(self, prompt: str) -> str:
        people: list[dict] = []
        for line in records(prompt):
            if "person" in line:
                people.append({"person": line["person"]["id"], "statements": []})
            elif "fact" in line and not people[-1]["statements"]:
                people[-1]["statements"].append({"text": line["fact"]["text"], "facts": [line["fact"]["id"]]})
        return json.dumps({"people": people})
