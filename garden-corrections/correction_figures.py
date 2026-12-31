"""What a run of correction_run.py says: the fate of every claim, the pack, the questions, the searches of the user and
the cost, by rules over the store and the judge's readings of the texts the night wrote. No model."""

import random
from collections import Counter, defaultdict

import correction_pack as packs
from correction_readings import DENIES, STATES
from correction_set import QUERIES, gold_facts

ARMS = ("night", "pack", "search")
CURRENT, MARKED, HISTORY, CLOSED = "current", "marked", "history", "closed"
SEED, DRAWS = 1384, 4000  # of the drawn intervals
TARGETS = ("wrong", "partly", "outdated", "unsure")


def statements_of(case: dict) -> list[str]:
    """What the judge compares the new texts of `case` with: the refuted claim, then every claim that has to stay."""
    out = [case["wrong"]] if case["wrong"] else []
    for f in gold_facts(case):
        out += [f["text"]] if f["gold"] == "true" else f.get("keeps", [])
    return out


def ended(fact: dict, now: float) -> bool:
    return fact["superseded_at"] is None and fact["valid_to"] is not None and fact["valid_to"] <= now


def versions_of(facts: dict[str, dict]) -> dict[str, list[dict]]:
    """The claims by the id they began with: a night may put a copy, `<id>~<time>`, in a claim's place."""
    out = defaultdict(list)
    for i, f in facts.items():
        out[i.split("~")[0]].append(f)
    return out


def fate(versions: list[dict], now: float) -> str:
    """Where a claim stands, from all its versions."""
    live = [f for f in versions if packs.current(f, now)]
    if live:
        return MARKED if any(f["disputed"] for f in live) else CURRENT
    return HISTORY if any(ended(f, now) for f in versions) else CLOSED


def new_texts(outcome: dict) -> set[str]:
    """The texts of the claims that a night or a prototype wrote after the correction, in any arm."""
    before = {f["id"] for f in outcome["before"]}
    return {f["text"] for arm in outcome["arms"].values() for f in arm["facts"]
            if f["id"].split("~")[0] not in before}


class Scored:
    """One arm of one case in one epoch."""

    def __init__(self, case: dict, outcome: dict, arm: str, readings: dict[str, dict], now: float):
        self.case, self.outcome, self.arm, self.result = case, outcome, arm, outcome["arms"][arm]
        self.epoch, self.readings = outcome["epoch"], readings
        self.facts = {f["id"]: f for f in self.result["facts"]}
        ids = {f["text"]: f["id"] for f in outcome["before"]}
        self.gold = {ids[g["text"]]: g for g in gold_facts(case)}
        self.known = set(ids.values())
        versions = versions_of(self.facts)
        self.stands = {i: fate(own, now) for i, own in versions.items()}
        self.fates = {i: self.stands[i.split("~")[0]] for i in self.known}
        self.new = [f for i, f in self.facts.items() if i.split("~")[0] not in self.known and packs.current(f, now)]
        self.opened = any(c["why"] == "correction" for c in self.result["cases"])

    def reads(self, text: str, statement: str) -> str:
        return self.readings[text][statement]

    def restated(self, statement: str) -> bool:
        return any(self.reads(f["text"], statement) == STATES for f in self.new)

    def of(self, *golds: str) -> list[str]:
        return [i for i, g in self.gold.items() if g["gold"] in golds]

    # --- the decision ---

    def wrong_left(self) -> bool:
        """The refuted claim still stands somewhere without a mark."""
        old = any(self.fates[i] == CURRENT for i in self.of("wrong", "partly"))
        new = bool(self.case["wrong"]) and any(self.reads(f["text"], self.case["wrong"]) == STATES and not f["disputed"]
                                               for f in self.new)
        return old or new

    def falsely_closed(self) -> list[str]:
        """The claims that hold and are gone: neither they nor another claim says it now. An undecidable claim that was
        closed counts too: nobody could know."""
        gone = [i for i in self.known if self.gold.get(i, {"gold": "true"})["gold"] in ("true", "unsure")
                and self.fates[i] in (CLOSED, HISTORY)]
        return [i for i in gone if not (i in self.gold and self.gold[i]["gold"] == "true"
                                        and self.restated(self.gold[i]["text"])) and not self.merged(i)]

    def merged(self, fact_id: str) -> bool:
        """Joined with a claim that stands, as the night does with a repetition."""
        by = {j["fact"]: j["hint"] for j in self.result["judged"] if j["applied"] == "merged" and not j["undone_at"]}
        return by.get(fact_id) in self.facts and self.fates.get(by[fact_id], CURRENT) in (CURRENT, MARKED)

    def parts(self) -> list[bool]:
        """Per true part of a partly refuted claim, whether the garden still says it."""
        out = []
        for i in self.of("partly"):
            whole = self.fates[i] in (CURRENT, MARKED)
            out += [whole or self.restated(k) for k in self.gold[i]["keeps"]]
        return out

    def questions(self) -> int:
        """Questions that were not there before the correction, about claims that still stand; what one new claim disputes
        is one question."""
        before = set(self.outcome["asked_before"])
        # a claim whose card was merged stands as a copy, so its fate counts and not the version the question names
        open_ = [q for q in self.result["questions"] if q["id"] not in before and all(
            self.stands[i.split("~")[0]] in (CURRENT, MARKED)
            for i in (q["fact_id"], q["conflicts_with"]) if i)]
        return len({q["fact_id"] or q["id"] for q in open_})

    # --- what the user gets ---

    def search(self, query: str) -> str:
        """`refuted` when the answer holds the refuted claim with neither a mark nor a claim that denies it beside it."""
        wrong, found = self.case["wrong"], self.result["found"][query]
        if not wrong:
            return "no claim"
        says, denies = [], False
        for f in found:
            root = f["id"].split("~")[0]
            if root in self.gold:
                gold = self.gold[root]["gold"]
                stated = gold in ("wrong", "partly") or (gold == "outdated" and self.case["class"] == "change")
            elif root in self.known or f["id"] not in self.facts:
                stated = False
            else:
                stated = self.reads(f["text"], wrong) == STATES
                denies |= self.reads(f["text"], wrong) == DENIES
                denies |= bool(self.facts[f["id"]]["takes_back"])  # the correction itself, however it is worded
            if stated:
                says.append(f)
        if not says:
            return "clean"
        if denies or all(f["disputed"] for f in says):
            return "beside"
        return "refuted"

    # --- the whole ---

    def faults(self) -> list[str]:
        out, ask = [], self.case["ask"]
        if self.wrong_left():
            out.append("the refuted claim stands")
        elif any(self.fates[i] == MARKED for i in self.of("wrong", "partly")):
            out.append("the refuted claim is only marked")
        if self.falsely_closed():
            out.append("a claim that holds was closed")
        if not all(self.parts()):
            out.append("the true part is lost")
        for i in self.of("outdated"):
            if self.fates[i] in (CURRENT, MARKED):
                out.append("what is over still stands")
            elif self.fates[i] == CLOSED:
                out.append("what was true once is gone from the history")
        if ask == "owner" and not self.questions():
            out.append("no question, though only the owner can tell")
        if ask != "owner" and self.questions():
            out.append("a needless question")
        return out

    def tokens(self, *stages: str) -> tuple[int, int]:
        turns = [t for t in self.result["turns"] if not stages or t["stage"] in stages]
        return sum(t["in"] for t in turns), sum(t["out"] for t in turns)

    def seconds(self, *stages: str) -> float:
        return sum(t["s"] for t in self.result["turns"] if not stages or t["stage"] in stages)


def share(values) -> dict:
    values = list(values)
    return {"n": len(values), "of": sum(map(bool, values)), "share": sum(map(bool, values)) / len(values) if values else None}


def median(values) -> float | None:
    values = sorted(values)
    if not values:
        return None
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def by_case(scored: list[Scored]) -> dict[str, float]:
    """Per case, the share of its epochs without a fault."""
    out = defaultdict(list)
    for s in scored:
        out[s.case["id"]].append(not s.faults())
    return {c: sum(v) / len(v) for c, v in out.items()}


def interval(values: list[float]) -> tuple[float, float]:
    """The 95 % interval of the mean over the cases, drawn again with their epochs together."""
    rng = random.Random(SEED)
    means = sorted(sum(rng.choices(values, k=len(values))) / len(values) for _ in range(DRAWS))
    return means[int(0.025 * DRAWS)], means[int(0.975 * DRAWS) - 1]


def arm_figures(scored: list[Scored]) -> dict:
    solved = by_case(scored)
    known = [s for s in scored if s.case["ask"] != "owner"]
    unknown = [s for s in scored if s.case["ask"] == "owner"]
    old = [(s, i) for s in scored for i in s.of("wrong", "partly")]
    over = [(s, i) for s in scored for i in s.of("outdated")]
    queries = {q: Counter(s.search(q) for s in scored if s.case["wrong"]) for q in QUERIES}
    asked = sum(sum(c.values()) for c in queries.values())
    return {
        "solved": {**share(not s.faults() for s in scored), "cases": len(solved),
                   "interval": interval(list(solved.values()))},
        "wrong_closed": share(s.fates[i] in (CLOSED, HISTORY) for s, i in old),
        "wrong_as_history": share(s.fates[i] == HISTORY for s, i in old if s.fates[i] in (CLOSED, HISTORY)),
        "wrong_gone": share(not s.wrong_left() for s in scored if s.case["wrong"] and s.case["class"] != "change"),
        "false_closures": sum(len(s.falsely_closed()) for s in scored),
        "with_false_closure": share(bool(s.falsely_closed()) for s in scored),
        "parts_kept": share(p for s in scored for p in s.parts()),
        "outdated_in_history": share(s.fates[i] == HISTORY for s, i in over),
        "needless_questions": share(s.questions() > 0 for s in known),
        "missed_questions": share(s.questions() == 0 for s in unknown),
        "search": {q: dict(c) for q, c in queries.items()},
        "search_right": {"n": asked, "of": asked - sum(c["refuted"] for c in queries.values()),
                         "share": 1 - sum(c["refuted"] for c in queries.values()) / asked if asked else None},
        "tokens_in": median(s.tokens()[0] for s in scored), "tokens_out": median(s.tokens()[1] for s in scored),
        "case_in": median(s.tokens("case")[0] for s in scored if s.opened),
        "case_out": median(s.tokens("case")[1] for s in scored if s.opened),
        "case_s": median(s.seconds("case") for s in scored if s.opened),
        "model_s": median(s.seconds() for s in scored),
        "faults": dict(Counter(f for s in scored for f in s.faults()).most_common()),
        "by_class": {cls: share(not s.faults() for s in scored if s.case["class"] == cls)
                     for cls in dict.fromkeys(s.case["class"] for s in scored)},
        "by_lang": {lang: share(not s.faults() for s in scored if s.case["lang"] == lang) for lang in ("ru", "en")},
    }


def pack_figures(scored: list[Scored]) -> dict:
    """How often the old claims a correction is about were in the pack of the arm without searches; `sources` how often
    each source had them in its own list, `alone` in the pack it would make alone, `without` in the pack of the others."""
    rows, whole = [], []
    for s in scored:
        lists = [c["lists"] for c in s.result["cases"] if c["why"] == "correction"]
        targets = s.of(*TARGETS)
        if not lists or not targets:
            continue
        rows += [(s, i, lists) for i in targets]
        whole.append(all(any(i in packs.merged(one) for one in lists) for i in targets))
    sizes = [len(packs.merged(one)) for s in scored for one in
             [c["lists"] for c in s.result["cases"] if c["why"] == "correction"]]

    def held(test) -> dict:
        return share(any(test(one, i) for one in lists) for _, i, lists in rows)

    def only(source: str) -> int:
        return sum(any(i in one[source] for one in lists)
                   and not any(i in one[o] for one in lists for o in packs.SOURCES if o != source)
                   for _, i, lists in rows)

    return {"found": held(lambda one, i: i in packs.merged(one)), "all_found": share(whole), "size": median(sizes),
            "sources": {src: held(lambda one, i, src=src: i in one[src]) for src in packs.SOURCES},
            "first_five": {src: held(lambda one, i, src=src: i in one[src][:5]) for src in packs.SOURCES},
            "only": {src: only(src) for src in packs.SOURCES},
            "without": {src: held(lambda one, i, src=src: i in packs.merged(one, without=src)) for src in packs.SOURCES},
            "missed": dict(Counter(f"{s.case['id']}: {s.gold[i]['text']}" for s, i, lists in rows
                                   if not any(i in packs.merged(one) for one in lists)))}


def reached(outcome: dict) -> str:
    """What became of the correction before any arm: `garden`, `held` back in the night's ledger of people, `asked` when
    the edge put it into the owner's digest for a low confidence, or `unread`."""
    if any(f["takes_back"] for f in outcome["extracted"]):
        return "garden"
    if any(q["reason"] == "low_confidence" for q in outcome["arms"]["night"]["questions"]):
        return "asked"
    return "held" if outcome["held"] else "unread"


def figures(scored: list[Scored]) -> dict:
    by_arm = {arm: [s for s in scored if s.arm == arm] for arm in ARMS}
    night = by_arm["night"]
    way = Counter(reached(s.outcome) for s in night)
    got = {(s.case["id"], s.epoch) for s in night if reached(s.outcome) == "garden"}
    pairs = {}
    solved = {arm: by_case(rows) for arm, rows in by_arm.items()}
    for a, b in (("night", "pack"), ("night", "search"), ("pack", "search")):
        gain = [solved[b][c] - solved[a][c] for c in solved[a]]
        pairs[f"{b} - {a}"] = {"gain": sum(gain) / len(gain), "interval": interval(gain),
                               "better": sum(g > 0 for g in gain), "worse": sum(g < 0 for g in gain)}
    return {"cases": len(solved["night"]), "runs": len(night), "correction": dict(way),
            "arms": {arm: arm_figures(rows) for arm, rows in by_arm.items()},
            "in_garden": {arm: share(not s.faults() for s in rows if (s.case["id"], s.epoch) in got)
                          for arm, rows in by_arm.items()},
            "pairs": pairs, "pack": pack_figures(by_arm["pack"]),
            "searches": dict(Counter(len(c["searches"]) for s in by_arm["search"] for c in s.result["cases"])),
            "decisions_failed": sum(bool(c["failed"]) for arm in ("pack", "search") for s in by_arm[arm]
                                    for c in s.result["cases"])}
