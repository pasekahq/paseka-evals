"""The people-identity scorer: from what the garden answered, on how many cards each gold person stands and at which
stage one was lost. A fact belongs to the gold person of the message it came from, unless it stands on the card of
another person of the case. No model and no Paseka process.
"""

import re
from itertools import combinations

EXTRACTION, CANDIDATE, JUDGE, MERGE, FALSE_MERGE = "extraction", "candidate", "judge", "merge", "false_merge"
STAGES = (EXTRACTION, CANDIDATE, JUDGE, MERGE, FALSE_MERGE)
STAGE_OF_VERDICT = {"different": JUDGE, "unsure": JUDGE, "same": MERGE}
SOURCE_PREFIX = "archive:"


def words(name: str) -> set[str]:
    """The words of a name that say who it is: without the relative of "Ann Lee's son", and with a Russian surname in
    one form for both genders. A name without letters is its own word."""
    name = name.casefold().replace("ё", "е").strip()
    found = re.findall(r"\w+", re.sub(r"^.*['’]s\b", "", name)) or re.findall(r"\w+", name)
    return {re.sub(r"(ов|ев|ин)а$", r"\1", w) for w in found} or {name}


def word_bearers(case: dict, gold_fields: tuple[str, ...]) -> dict[str, set[str | None]]:
    """Per word, the ids of the people of the case whom it may call, the owner's being None; a gold person by the names
    in `gold_fields`."""
    called = {None: [case["owner"]["name"], *case["owner"]["aliases"]],
              **{p["id"]: [n for f in gold_fields for n in p[f]] for p in case["people"]},
              **{p["id"]: p["names"] + p["labels"] for p in case["others"]}}
    out = {}
    for person, names in called.items():
        for w in set().union(*map(words, names)):
            out.setdefault(w, set()).add(person)
    return out


def bearers(name: str, by_word: dict[str, set[str | None]]) -> set[str | None]:
    """Whom `name` may call: the person of its words of one person, else those who share all its known words."""
    known = [by_word[w] for w in words(name) if w in by_word]
    return set.intersection(*([b for b in known if len(b) == 1] or known)) if known else set()


def fact_people(card: dict, origins: dict) -> tuple[set[str], int]:
    """The gold people of the card's facts, and how many sources of them are no message of the case."""
    people, untraced = set(), 0
    for sources in card["facts"].values():
        for ref, second in sources:
            messages = origins.get(ref.removeprefix(SOURCE_PREFIX), {})
            if second in messages:
                people.add(messages[second])
            else:
                untraced += 1
    return people - {None}, untraced


def people_on(card: dict, of_facts: set[str], by_word: dict[str, set[str | None]], case: dict) -> tuple[set[str], bool]:
    """The gold people whose card this is, and whether it is also another person's. The card of another person is no
    gold person's, whatever facts it holds; one that also bears a gold person's name is both people's; any other is of
    the gold people of its facts. A name the two kinds share decides nothing."""
    gold, others = ({p["id"] for p in case[k]} for k in ("people", "others"))
    borne = [b for n in [card["name"], *card["aliases"]] if (b := bearers(n, by_word))]
    if not any(b <= others for b in borne):
        return of_facts, False
    named = [b for b in borne if b <= gold]
    return (of_facts.union(*(b for b in named if not b & of_facts)), True) if named else (set(), False)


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
    by_word, by_name = word_bearers(case, ("names", "labels")), word_bearers(case, ("names",))
    gold = {p["id"] for p in case["people"]}
    held, mixed, unnamed, untraced = {}, [], [], 0
    for card in answers["cards"]:
        if card["owner"]:
            continue
        of_facts, lost = fact_people(card, origins)
        untraced += lost
        on, with_other = people_on(card, of_facts, by_word, case)
        held[card["entity"]] = on
        if with_other or len(on) > 1:
            mixed.append(card["entity"])
        named = [bearers(n, by_name) for n in [card["name"], *card["aliases"]]]
        if on and not any(b <= gold and b & on for b in named):
            unnamed.append(card["entity"])
    # after a merge into the owner the facts say nothing of whose they were, the merged name does
    taken = [words(n) for n in answers["merged_into_owner"]]
    with_owner = {p["id"] for p in case["people"] if any(words(n) in taken for n in p["names"] + p["labels"])}
    if with_owner:
        mixed += [c["entity"] for c in answers["cards"] if c["owner"]]
    people = {}
    for p in (p["id"] for p in case["people"]):
        cards = [c for c, on in held.items() if p in on]
        if p in with_owner or set(cards) & set(mixed):
            stage = FALSE_MERGE
        elif not cards:
            stage = EXTRACTION
        else:
            stage = stage_between(cards, answers["verdicts"]) if len(cards) > 1 else None
        people[p] = {"cards": cards, "stage": stage}
    return {"people": people, "split": [p for p, r in people.items() if len(r["cards"]) > 1], "mixed": mixed,
            "unnamed": unnamed, "questions": answers["questions"], "untraced": untraced}
