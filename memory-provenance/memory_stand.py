"""The stand of turn-speed/ with what this eval needs besides one owner turn: the archive, events of other agents, facts
agents keep, a night, and what the garden tells."""

import json
import re
import subprocess
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "turn-speed"), str(HERE.parent)]

import event  # noqa: E402
from stand import CALL_TIMEOUT_S, POLL_S, Failure, Stand  # noqa: E402
from story import Kept, Report  # noqa: E402
from turn_row import Turn  # noqa: E402

NIGHT_TIMEOUT_S = 1800
SEARCHES = ("lists", "list", "bullet points")
ABOUT_LISTS = re.compile(r"\b(?:lists?|bullets?|bulleted)\b", re.IGNORECASE)
MOST_FACTS = 50  # of one search
OWNER = "owner"  # C7's id of the owner's entity
QUOTA_OUT = "gateway quota_exhausted"  # in the error of a night that ended for want of quota
# In the last line of a night's report: work a further night would take.
LEFT = ("waiting", "left", "deferred", "judge_failures", "judge_dropped", "judge_timeouts", "merge_failures",
        "merge_dropped", "merge_timeouts")
LEFT_OF_STAGE = {"cards": ("left",), "summaries": ("left", "refused")}
CUT_SHORT = ("error", "pull_error", "over_limit", "hint_wait_timed_out", "deferred_error")


class QuotaOut(Failure):
    """No login of the route has quota left."""


class MemoryStand(Stand):
    def prepare(self) -> None:
        super().prepare()
        for path in (Path(self.config["memory"]["archive"]).parent, Path(self.config["night"]["state"])):
            path.mkdir(mode=0o700, parents=True)

    def launch(self, plugins: tuple[str, ...]) -> None:
        """Starts the daemons, the archive last. The trace starts empty."""
        Path(self.config["engine"]["trace_file"]).unlink(missing_ok=True)
        super().launch(plugins)
        self.serve("memory", "paseka-memory ready ")

    def run_turn(self, start) -> Turn:
        self.signals.arm()
        return super().run_turn(start)

    def answered(self, turn: Turn) -> None:
        """A Failure unless `turn` has an answer."""
        if turn.error:
            raise Failure("; ".join([turn.error, *(self.model.refused if self.model else [])]))

    def settled(self, turn: Turn) -> None:
        """A Failure unless `turn`, the last one, has an answer and all turns went as the stand and the script want."""
        self.answered(turn)
        self.step = "read the turn"
        if broken := self.read(turn)[1]:
            raise Failure("; ".join(broken))

    def receive(self, report: Report) -> Turn:
        """The turn of the event that `report` is, delivered as the owner's channel does it."""
        # The engine takes an event only while a channel waits for it.
        channel = ThreadPoolExecutor(1)
        held = channel.submit(self.call_engine, "inbox_turns", {"session": self.session}, self.turn_timeout)
        channel.shutdown(wait=False)
        number = ""

        def start(turn: Turn) -> str:
            nonlocal number
            number = self.inject(report, turn.submitted_at, held)
            return number

        turn = self.run_turn(start)
        self.answered(turn)
        self.step = "report the delivery"
        named = {"session": self.session, "turn": number}
        if not self.call_engine("report_delivery", named | {"delivery": "sent"})["ok"]:
            raise Failure(f"the engine did not take the delivery of the event of {report.card}")
        # The engine ends without waiting for the channel only once the delivery was read.
        self.call_engine("status", named)
        return turn

    def inject(self, report: Report, at: float, held: Future) -> str:
        """Gives the event to the engine, which hands its turn to the channel that `held` waits on; the turn's id."""
        given = {"event_id": event.event_id(report), "kind": event.KIND, "prompt": event.prompt_of(report, at),
                 "lease": f"lease-{report.card}", "attempt": 1}
        deadline = time.monotonic() + CALL_TIMEOUT_S
        while not (taken := self.call_engine("inject", given))["accepted"]:
            if held.done():
                held.result()
            if time.monotonic() > deadline:
                raise Failure(f"the engine did not take the event of {report.card} within {CALL_TIMEOUT_S} s")
            time.sleep(POLL_S)
        if (handed := held.result(CALL_TIMEOUT_S).get("turn")) != taken["turn"]:
            raise Failure(f"the channel got the turn {handed} instead of {taken['turn']}")
        return taken["turn"]

    def keep(self, kept: Kept) -> None:
        self.step = "keep a fact"
        said = self.call_garden("propose", {"fact": kept.fact, "entity": "owner", "kind": "person",
                                            "source_kind": "agent", "source_ref": f"agent:{kept.agent}"})
        if said["status"] != "seeded":
            raise Failure(f"the garden did not take {kept.fact!r}: {said}")

    def facts(self) -> list[dict]:
        """What the garden tells of the facts about lists: those it finds, the past ones of the owner and of the people
        they are about, and the candidates that wait in the digest."""
        self.step = "ask the garden"
        found, people = {}, {OWNER}
        for words in SEARCHES:
            for fact in self.call_garden("search", {"q": words, "k": MOST_FACTS, "private": True,
                                                    "no_miss": True})["facts"]:
                found[fact["fact_id"]] = told(fact, "unprocessed" if fact.get("unprocessed") else "current")
                if fact.get("kind") == "person" and not fact.get("unprocessed"):
                    people.add(fact["entity"])
        for person in sorted(people):
            for fact in self.call_garden("person_facts", {"entity": person, "part": "past", "limit": 200})["facts"]:
                found[fact["fact_id"]] = told(fact, "past")
        # A contradiction the night's judge found is in the digest with a candidate that is a fact already.
        facts = {(fact["text"], fact["evidence"]["source_ref"]) for fact in found.values()}
        for item in self.call_garden("digest", {})["items"]:
            candidate = item["candidate"]
            if (candidate["fact"], candidate["source_ref"]) not in facts:
                found[item["proposal_id"]] = told({
                    "entity": None, "valid_from": None, **candidate, "fact_id": item["proposal_id"],
                    "disputed": item["reason"] == "contradiction", "conflicts_with": item.get("conflicts_with")},
                    "digest")
        return [found[key] for key in sorted(found) if ABOUT_LISTS.search(found[key]["text"])]

    def nights(self, most: int) -> list[dict]:
        """Runs the night over everything written so far until one leaves nothing for another, at most `most` times: the
        last line of each report. A Failure when the last one still leaves something."""
        totals = []
        while True:
            total, said = self.night()
            totals.append(total)
            seeds = self.call_garden("seedbed_take", {"limit": 100})["records"]
            if not (problems := unfinished(total, len(seeds))):
                return totals
            if len(totals) == most:
                raise Failure(f"the night is not whole: {', '.join(problems)}: {said}")

    def night(self) -> tuple[dict, str]:
        """One run of the night: the last line of its report, and what it printed. A Failure unless it ended by
        itself."""
        self.step = "run the night"
        # It takes only the records written before the whole second it starts in.
        time.sleep(1 - time.time() % 1)
        state = Path(self.config["night"]["state"])
        before = set(state.glob("runs/*.jsonl"))
        try:
            done = subprocess.run([self.build / "paseka-engine", "night", "--config", self.toml], cwd=state,
                                  env=self.env(), umask=0o077, start_new_session=True, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=NIGHT_TIMEOUT_S)
        except subprocess.TimeoutExpired as e:
            raise Failure(f"the night did not end within {NIGHT_TIMEOUT_S} s") from e
        said = done.stderr.strip()
        if done.returncode:
            raise (QuotaOut if QUOTA_OUT in said else Failure)(
                f"the night failed with exit status {done.returncode}: {said}")
        reports = list(set(state.glob("runs/*.jsonl")) - before)
        if len(reports) != 1:
            raise Failure(f"the night left {len(reports)} reports instead of one: {said}")
        return json.loads(reports[0].read_text("utf-8").splitlines()[-1]), said


def unfinished(total: dict, seeds: int) -> list[str]:
    """Why the night whose report ends with `total` is not whole, with `seeds` records still in the seedbed."""
    problems = [] if total["stop"] == "done" else [f"stop {total['stop']}"]
    problems += [f"{name} {total[name]}" for name in (*LEFT, *CUT_SHORT) if total[name]]
    problems += [f"{stage} {name} {total[stage][name]}" for stage, names in LEFT_OF_STAGE.items() for name in names
                 if total[stage][name]]
    states = {source["source"]: source["state"] for source in total["sources"]}
    problems += [f"source {name} {state}" for name, state in states.items() if state in ("not_reached", "stopped")]
    if states.get("dialogue") == "empty" or "dialogue" not in states:
        problems.append("no dialogue in the archive")
    return problems + ([f"seedbed {seeds}"] if seeds else [])


def told(fact: dict, state: str) -> dict:
    """A fact or a candidate of C7 as a row has it, None for what the build does not tell."""
    statements = fact.get("statements")
    return {"id": fact["fact_id"], "text": fact["fact"], "entity": fact["entity"],
            "source_kind": fact.get("source_kind"), "state": state,
            "disputed": fact.get("disputed", False), "conflicts_with": fact.get("conflicts_with"),
            "valid_from": fact["valid_from"], "valid_to": fact.get("valid_to"), "expires_at": fact.get("expires_at"),
            "evidence": {"source_ref": fact["source_ref"], "quote": fact.get("quote")},
            "proof_count": fact.get("proof_count"), "agents": statements["agents"] if statements else None,
            "owner": statements["owner"] if statements else None}
