"""The people-identity scorer: from what the garden answered, on how many cards each gold person stands and at which
stage one was lost. A fact belongs to the gold person of the message it came from. No model and no Paseka process.
"""

import re
from itertools import combinations

EXTRACTION, CANDIDATE, JUDGE, MERGE, FALSE_MERGE = "extraction", "candidate", "judge", "merge", "false_merge"
STAGES = (EXTRACTION, CANDIDATE, JUDGE, MERGE, FALSE_MERGE)
STAGE_OF_VERDICT = {"different": JUDGE, "unsure": JUDGE, "same": MERGE}
SOURCE_PREFIX = "archive:"


def words(name: str) -> set[str]:
    return set(re.findall(r"\w+", name.casefold().replace("ё", "е")))


def people_of_cards(answers: dict, origins: dict) -> tuple[dict[str, dict[str, int]], int]:
    """Per card but the owner's, its facts by gold person; and the facts whose source is no message of the case."""
    cards, untraced = {}, 0
    for card in answers["cards"]:
        if card["owner"]:
            continue
        held = {}
        for sources in card["facts"].values():
            people = set()
            for ref, second in sources:
                messages = origins.get(ref.removeprefix(SOURCE_PREFIX), {})
                if second in messages:
                    people.add(messages[second])
                else:
                    untraced += 1
            for person in people - {None}:
                held[person] = held.get(person, 0) + 1
        cards[card["entity"]] = held
    return cards, untraced


def stage_between(cards: list[str], verdicts: list[dict]) -> str:
    """The earliest stage that keeps the cards of one person apart: cards are joined by the pairs that got furthest
    first, and the stage of the pair that makes them one is the answer."""
    outcome = {}
    for v in sorted(verdicts, key=lambda v: v["id"]):
        outcome[frozenset((v["a"], v["b"]))] = STAGE_OF_VERDICT[v["verdict"]]
    group = {c: c for c in cards}
    for stage in (MERGE, JUDGE, CANDIDATE):
        for a, b in combinations(cards, 2):
            if outcome.get(frozenset((a, b)), CANDIDATE) == stage and group[a] != group[b]:
                old = group[a]
                group = {c: group[b] if g == old else g for c, g in group.items()}
        if len(set(group.values())) == 1:
            return stage
    raise ValueError("one card has no stage between")


def score(case: dict, origins: dict, answers: dict) -> dict:
    """The case's figures from `answers`: `cards` (entity, name, aliases, owner, facts with their sources), `verdicts`
    on pairs of live cards, `merged_into_owner` (names of the entities merged into the owner's) and `questions`."""
    held, untraced = people_of_cards(answers, origins)
    called = {c["entity"]: set().union(*map(words, [c["name"], *c["aliases"]])) for c in answers["cards"]}
    names = {p["id"]: set().union(*map(words, p["names"])) for p in case["people"]}
    mixed = [c for c, on in held.items() if len(on) > 1]
    # after a merge into the owner the facts say nothing of whose they were, the merged name does
    taken = [words(n) for n in answers["merged_into_owner"]]
    with_owner = {p["id"] for p in case["people"] if any(words(n) in taken for n in p["names"] + p["labels"])}
    if with_owner:
        mixed += [c["entity"] for c in answers["cards"] if c["owner"]]
    people = {}
    for p in names:
        cards = [c for c, on in held.items() if p in on]
        if p in with_owner or set(cards) & set(mixed):
            stage = FALSE_MERGE
        elif not cards:
            stage = EXTRACTION
        else:
            stage = stage_between(cards, answers["verdicts"]) if len(cards) > 1 else None
        people[p] = {"cards": cards, "stage": stage}
    return {"people": people, "split": [p for p, r in people.items() if len(r["cards"]) > 1], "mixed": mixed,
            "unnamed": [c for c, on in held.items() if on and not any(called[c] & names[p] for p in on)],
            "questions": answers["questions"], "untraced": untraced}
