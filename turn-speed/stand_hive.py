"""The hive of the stand: its programs, made from the release in a directory of the stand, and its cards. The hive's
daemon does not run, so a card starts only in a pass of the dispatcher that a scenario's setup asks for."""

import json
import shlex
import shutil
import sys
import time
import zipfile
from collections.abc import Callable
from pathlib import Path

STATES = ("created", "queued", "running", "check", "review", "done", "blocked", "cancelled")
REACH_TIMEOUT_S = 30
PASS_S = 0.2

# In the place of Claude Code. It repeats its input, which is how a head confirms each message it got, a steer too, and
# ends only with its input.
HEAD = "#!/bin/sh\nexec cat\n"


def install(build: Path, directory: Path, command: Path, head: Path) -> None:
    """Puts the hive of the release `build` into `directory`, its CLI at `command` and the stand-in for the heads'
    program at `head`."""
    code = directory / "hive-py"
    shutil.copytree(build / "hive-py", code)
    # The CLI and the runner it starts both import from `code`.
    for wheel in sorted((code / "wheels").glob("*.whl")):
        with zipfile.ZipFile(wheel) as packed:
            packed.extractall(code)
    run = shlex.join([sys.executable, str(code / "scripts/hive.py")])
    for program, text in ((command, f'#!/bin/sh\nexec {run} "$@"\n'), (head, HEAD)):
        program.write_text(text, "utf-8")
        program.chmod(0o755)


class Cards:
    """The cards of the store. `cli` runs the release's `paseka-hive` and returns what it printed; the scripts of
    `finish` go into `scripts`."""

    def __init__(self, cli: Callable[..., str], scripts: Path):
        self.cli, self.scripts = cli, scripts

    def create(self, title: str, goal: str, details: str = "") -> str:
        """Files a task of the owner, which a judge would accept; its id. It waits until a pass starts it."""
        return self.new(title, goal, "--body", details, "--accept-review", "The report answers the goal.")

    def new(self, title: str, goal: str, *options: str) -> str:
        return json.loads(self.cli("create", "--json", "--title", title, "--goal", goal, "--step", "2", "--source",
                                   "msg:synthetic", "--created-by", "secretary", *options))["id"]

    def start(self, *cards: str) -> None:
        """Runs passes of the dispatcher until a head of each of `cards` runs. A pass starts every card that waits, so
        one that has to wait is created afterwards. Three heads run at most."""
        self.reach(cards, lambda card: card["state"] == "running" and card["runs"][-1]["status"] == "running")

    def finish(self, title: str, goal: str, report: str) -> str:
        """A card that is done with `report`; its id. A script writes the report, so no head and no judge has to. As
        with `start`, every card that waits starts."""
        script = self.scripts / f"report-{len(list(self.scripts.glob('report-*.sh')))}.sh"
        script.write_text(f"echo {shlex.quote(report)}\n", "utf-8")
        card = self.new(title, goal, "--script", str(script), "--deliver", "local")
        self.reach([card], lambda card: card["state"] == "done")
        return card

    def reach(self, cards: tuple[str, ...] | list[str], reached: Callable[[dict], bool]) -> None:
        deadline = time.monotonic() + REACH_TIMEOUT_S
        while True:
            self.cli("tick")
            late = [card for card in map(self.show, cards) if not reached(card)]
            if not late:
                return
            if time.monotonic() > deadline or any(card["state"] in ("blocked", "cancelled") for card in late):
                raise ValueError("the hive did not bring its cards so far: " + "; ".join(
                    f"{card['title']!r} is {card['state']} ({card['block_reason']}), its runs "
                    f"{[(run['status'], run['error']) for run in card['runs']]}" for card in late))
            time.sleep(PASS_S)

    def show(self, card: str) -> dict:
        return json.loads(self.cli("show", card, "--json"))

    def all(self) -> dict[str, dict]:
        """Every card by its id, the cancelled ones too, with its steers and runs."""
        states = [word for state in STATES for word in ("--state", state)]
        return {card["id"]: self.show(card["id"]) for card in json.loads(self.cli("list", "--json", *states))}
