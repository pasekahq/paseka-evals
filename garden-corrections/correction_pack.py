"""The pack of candidates of one correction (paseka#1384, the design of 2026-12-31): the old statements it may be
about, from four sources, merged without repeats, at most LIMIT, no distance threshold. No model."""

import re
import time

LIMIT = 25  # the design says 20 to 30
DEPTH = 25  # of the list of each source
PER_CARD = 8
AROUND, NEAR_S = 12, 36 * 3600  # neighbouring messages: that many away at most, and that long before or after
SOURCES = ("vector", "words", "cards", "talk")
ASSISTANT = "paseka assistant"
WORD = re.compile(r"\w+")
STEM_LEAST, ENDING = 3, 2
ARCHIVE = "archive:"


def current(fact: dict, now: float) -> bool:
    return fact["superseded_at"] is None and (fact["valid_to"] is None or fact["valid_to"] > now)


def dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def words_of(text: str) -> list[str]:
    return WORD.findall(text.casefold())


def inflected(word: str, said: list[str]) -> bool:
    """Whether one of the words `said` is `word`, perhaps with another ending."""
    stem = word[:max(STEM_LEAST, len(word) - ENDING)]
    return any(w.startswith(stem) and abs(len(w) - len(word)) <= ENDING for w in said)


def named_in(names: list[str], person: bool, said: list[str]) -> bool:
    """Whether the words `said` name an entity: all words of one of its names, or a person's first name alone."""
    return any(own and (all(inflected(w, said) for w in own)
                        or (person and len(own[0]) >= STEM_LEAST and inflected(own[0], said)))
               for own in map(words_of, names))


def by_likeness(ids: list[str], trigger: str, vectors: dict) -> list[str]:
    own = vectors.get(trigger)
    if own is None:
        raise RuntimeError(f"fact {trigger} has no vector")
    return sorted((i for i in ids if i in vectors), key=lambda i: (-dot(own, vectors[i]), i))


def by_turns(lists: list[list[str]], most: int) -> list[str]:
    """The first of every list, then the second of every list, and so on, each item once."""
    out: list[str] = []
    for rank in range(max(map(len, lists), default=0)):
        for ids in lists:
            if rank < len(ids) and ids[rank] not in out:
                out.append(ids[rank])
    return out[:most]


def merged(lists: dict[str, list[str]], without: str | None = None) -> list[str]:
    return by_turns([lists[s] for s in SOURCES if s != without], LIMIT)


class Archive:
    """The entries of a stand's archive in the order they were stored, by item id and by source."""

    def __init__(self, stand):
        self.by_source: dict[str, list[dict]] = {}
        self.place: dict[str, tuple[str, int]] = {}
        for source in (s["source"] for s in stand.archive("sources", {})["sources"]):
            entries, after = [], 0
            while True:
                page = stand.archive("list", {"source": source, "after": after, "limit": 500})
                entries += [{**e, "source": source} for e in page["entries"]]
                if not page["more"]:
                    break
                after = entries[-1]["seq"]
            self.by_source[source] = sorted(entries, key=lambda e: (e.get("at") or 0, e["seq"]))
            for n, e in enumerate(self.by_source[source]):
                self.place[e["id"]] = (source, n)

    def entry(self, item: str) -> dict | None:
        place = self.place.get(item)
        return self.by_source[place[0]][place[1]] if place else None

    def near(self, item: str, around: int, seconds: float | None = None) -> list[dict]:
        """The entries around `item` in its source, it among them; of a document, it alone."""
        if item not in self.place:
            return []
        source, n = self.place[item]
        entries = self.by_source[source]
        own = entries[n]
        if source == "files":
            return [own]
        conversation = own["external_id"].split("/")[0]
        return [e for e in entries[max(0, n - around):n + around + 1]
                if e["external_id"].split("/")[0] == conversation
                and (seconds is None or abs((e.get("at") or 0) - (own.get("at") or 0)) <= seconds)]


def item_of(fact: dict) -> str | None:
    ref = fact["source_ref"]
    return ref[len(ARCHIVE):].split("#")[0] if ref.startswith(ARCHIVE) else None


def candidates(stand, trigger: dict, by_words, archive: Archive) -> dict[str, list[str]]:
    """Per source, the ids of the current facts it offers for the fact `trigger`, best first, at most DEPTH."""
    now = time.time()
    facts = {f["id"]: f for f in stand.facts() if current(f, now) and f["id"] != trigger["id"]}
    vectors = stand.vectors()
    ranked = by_likeness(list(facts), trigger["id"], vectors)
    item = item_of(trigger)
    said = (archive.entry(item) or {}).get("text", "") if item else ""
    words = words_of(f"{trigger['text']} {said}")
    cards = []
    for e in stand.entities():
        owners = e["id"] == trigger["entity"] or e["id"] == "owner" or e["name"].casefold() == ASSISTANT
        if owners or named_in(e["names"], e["kind"] == "person", words):
            cards.append([i for i in ranked if facts[i]["entity"] == e["id"]][:PER_CARD])
    # the correction's own card first, then the cards by their best fact
    cards = sorted(filter(None, cards), key=lambda ids: (facts[ids[0]]["entity"] != trigger["entity"],
                                                         ranked.index(ids[0])))
    near = [e["id"] for e in archive.near(item, AROUND, NEAR_S)] if item else []
    talk = [i for i in ranked if item_of(facts[i]) in near]
    talk.sort(key=lambda i: abs(near.index(item_of(facts[i])) - near.index(item)))
    return {"vector": ranked[:DEPTH], "words": [i for i in by_words(trigger["text"], DEPTH + 1) if i in facts][:DEPTH],
            "cards": by_turns(cards, DEPTH), "talk": talk[:DEPTH]}
