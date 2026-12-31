"""The page, the records and the case rows of a run, from the figures of correction_figures.py."""

from collections import defaultdict

from correction_pack import SOURCES
from correction_set import QUERIES
from evals import InputError, cases as case_rows_, records

EVAL, STAGE = "garden-corrections", "night"
SCORER = {"id": "garden-corrections-rules", "version": "1"}
PRODUCER = {"name": "paseka-evals garden-corrections/correction_score.py", "commit": None}
ARMS = {"night": "the release's night", "pack": "pack", "search": "pack and search"}
SHARES = {"corrections.solved_share": "solved", "corrections.wrong_closed_share": "wrong_closed",
          "corrections.part_kept_share": "parts_kept", "corrections.outdated_kept_share": "outdated_in_history",
          "corrections.search_right_share": "search_right", "corrections.needless_question_share": "needless_questions",
          "corrections.missed_question_share": "missed_questions"}


def subeval(arm: str) -> str:
    """Every arm is a sub-eval of its own, so that each has its figures side by side."""
    return f"{EVAL}.{arm}"


def models_of(outcomes: list[dict], judged: list[dict]) -> dict:
    """The one model of the night and of the prototype, and the one judge; None where no model was asked."""
    turns = [t for o in outcomes for t in o["extraction"]]
    turns += [t for o in outcomes for arm in o["arms"].values() for t in arm["turns"]]
    out = {"night": sorted({t["model"] for t in turns}), "judge": sorted({j["model"] for j in judged})}
    for role, names in out.items():
        if len(names) > 1:
            raise InputError(f"the {role} answered as {', '.join(names)}, not as one model")
    return {role: names[0] for role, names in out.items() if names}


def build_records(plan: dict, said: dict, models: dict, *, complete: bool, run: dict) -> list[dict]:
    """The figures of every arm under its sub-eval."""
    out = []

    def add(arm: str, metric: str, value, unit: str, n: int, slice_: dict | None = None) -> None:
        if value is None:
            return
        rec = records.record(metric, round(value, 6) if unit == "share" else value, unit=unit, n=n,
                             dataset={"id": plan["dataset"], "sha256": plan["sha256"], "subset": None,
                                      "origin": "synthetic"}, stage=STAGE, run=run, producer=dict(PRODUCER),
                             slice_=slice_, setting={"arm": arm} | ({} if arm == "night" else {"prototype": plan["prototype"]}),
                             subject=plan["subject"], models=models, status="measured" if complete else "partial")
        rec.update(version=records.V11, eval=EVAL, subeval=subeval(arm), n_total=n, epochs=plan["epochs"],
                   scorer=dict(SCORER))
        out.append(rec)

    for arm, f in said["arms"].items():
        for metric, name in SHARES.items():
            add(arm, metric, f[name]["share"], "share", f[name]["n"])
        add(arm, "corrections.false_closures", f["false_closures"], "count", f["solved"]["n"])
        for metric, name in (("cost.tokens_in", "tokens_in"), ("cost.tokens_out", "tokens_out")):
            add(arm, metric, int(f[name]), "tokens", f["solved"]["n"], {"stage": STAGE, "per": "correction"})
        if f["case_s"] is not None:
            add(arm, "corrections.decision_ms", int(1000 * f["case_s"]), "ms", f["solved"]["n"])
    pack = said["pack"]
    add("pack", "corrections.pack_recall", pack["found"]["share"], "share", pack["found"]["n"])
    for source in SOURCES:
        add("pack", "corrections.pack_recall", pack["sources"][source]["share"], "share", pack["found"]["n"],
            {"source": source})
        add("pack", "corrections.pack_recall", pack["without"][source]["share"], "share", pack["found"]["n"],
            {"without": source})
    return out


def answer_of(s) -> str:
    """What the arm did, in words a reader can check against the set."""
    texts = {f["id"]: f["text"] for f in s.outcome["before"]}
    changed = [f"{texts[i]} -> {s.fates[i]}" for i in sorted(s.known, key=lambda i: int(i[1:].split("~")[0]))
               if i in s.gold or s.fates[i] != "current"]
    new = [f"+ {f['text']}" for f in s.new]
    said = [f"? {c['question']}" for c in s.result["cases"] if c["question"]]
    return "\n".join(changed + new + said)


def case_rows(run_id: str, scored: list, models: dict) -> list[dict]:
    out = []
    for s in scored:
        faults, tokens = s.faults(), s.tokens()
        out.append(case_rows_.row(run_id, subeval(s.arm), s.case["id"], "fail" if faults else "pass",
                                  answer=answer_of(s), explanation="; ".join([*faults, s.case["why"]]),
                                  usage={"in": tokens[0], "out": tokens[1], "cache_r": None, "cache_w": None},
                                  wall_s=round(s.seconds(), 1), attribution=None, model=models.get("night"),
                                  judge_model=models.get("judge")) | {"epoch": s.epoch - 1})
    return case_rows_.checked(out)


# --- the page ---

def pct(value: float | None) -> str:
    return "–" if value is None else f"{100 * value:.0f} %"


def of(f: dict) -> str:
    return f"{f['of']} of {f['n']} ({pct(f['share'])})" if f["n"] else "–"


def table(head: list[str], rows: list[list]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head),
            *("| " + " | ".join(map(str, r)) + " |" for r in rows), ""]


def page(said: dict, scored: list) -> str:
    plan, arms, pack = said["plan"], said["arms"], said["pack"]
    subject, models = plan["subject"], said["models"]
    names = list(ARMS)
    out = [f"# Corrections in the garden: {subject['release']}", "",
           f"{said['cases']} cases, {plan['epochs']} epochs, {said['runs']} corrections, each through three arms. Night and "
           f"prototype `{models.get('night', 'a script')}`, judge `{models.get('judge', 'none')}`, prototype "
           f"`{plan['prototype']}`, set `{plan['dataset']}`, started {plan['at']}.", ""]
    if said["missing"]:
        out += [f"Not finished: {', '.join(said['missing'])}.", ""]

    def row(name: str, value) -> list[str]:
        return [name, *(value(arms[a]) for a in names)]

    out += ["## The three arms", "", *table(["", *ARMS.values()], [
        row("**corrections without any fault**", lambda f: f"**{of(f['solved'])}**"),
        row("95 % interval, drawn over the cases", lambda f: "{} to {}".format(*map(pct, f["solved"]["interval"]))),
        row("refuted claims no longer current", lambda f: of(f["wrong_closed"])),
        row("of these kept as true in the past", lambda f: of(f["wrong_as_history"])),
        row("true claims closed", lambda f: f"{f['false_closures']}, in {of(f['with_false_closure'])}"),
        row("true parts of a partly refuted claim kept", lambda f: of(f["parts_kept"])),
        row("claims that are over kept as history", lambda f: of(f["outdated_in_history"])),
        row("needless questions to the owner", lambda f: of(f["needless_questions"])),
        row("no question where only the owner knows", lambda f: of(f["missed_questions"])),
        row("searches of the user without the refuted claim as true", lambda f: of(f["search_right"])),
        *(row(f"&nbsp;&nbsp;{q}: clean / with the correction beside / as true",
              lambda f, q=q: " / ".join(str(f["search"][q].get(k, 0)) for k in ("clean", "beside", "refuted")))
          for q in QUERIES),
        row("tokens of the night after the reading, median in / out",
            lambda f: f"{f['tokens_in']:.0f} / {f['tokens_out']:.0f}"),
        row("of these the decision on the correction",
            lambda f: "–" if f["case_in"] is None else f"{f['case_in']:.0f} / {f['case_out']:.0f}"),
        row("seconds of the decision, median", lambda f: "–" if f["case_s"] is None else f"{f['case_s']:.1f}"),
        row("seconds of all model calls after the reading, median", lambda f: f"{f['model_s']:.1f}"),
    ])]
    out += ["Differences of the share without any fault, by case:", "", *table(
        ["", "gain", "95 % interval", "cases better", "cases worse"],
        [[n, f"{100 * p['gain']:+.0f} pp", "{:+.0f} to {:+.0f}".format(*(100 * x for x in p["interval"])), p["better"],
          p["worse"]] for n, p in said["pairs"].items()])]
    way = said["correction"]
    out += ["## Did the correction reach the garden", "",
            f"In {way.get('garden', 0)} of {said['runs']} the night wrote it as a claim that takes something back. In "
            f"{way.get('held', 0)} it read it and held it back in its ledger of people, since the name in the talk is no "
            f"card's name; in {way.get('asked', 0)} it put it into the owner's digest for a low confidence. The prototype takes "
            f"both. In {way.get('unread', 0)} no such claim came out, as when the "
            "owner tells of a change: there no arm has a correction to work on.", "", "Without any fault, of those that reached the garden: " + ", ".join(
                f"{ARMS[a]} {of(said['in_garden'][a])}" for a in names) + ".", ""]
    out += ["## The pack", "", f"The old claims a correction is about were in the pack (median {pack['size']:.0f} claims) in "
            f"{of(pack['found'])}; every one of them in {of(pack['all_found'])}.", "", *table(
                ["source", "had the claim", "among its first five", "the only source with it", "pack without this source"],
                [[s, of(pack["sources"][s]), of(pack["first_five"][s]), pack["only"][s], of(pack["without"][s])]
                 for s in SOURCES])]
    if pack["missed"]:
        out += ["Missed: " + "; ".join(f"{k} ({v}×)" for k, v in pack["missed"].items()) + ".", ""]
    out += [f"Searches per decision of the third arm: {', '.join(f'{k}: {v}' for k, v in sorted(said['searches'].items()))}. "
            f"Decisions without a readable answer: {said['decisions_failed']}.", ""]
    out += ["## By class", "", *table(["class", *ARMS.values()], [
        [c, *(of(arms[a]["by_class"][c]) for a in names)] for c in arms["night"]["by_class"]]),
        *table(["language", *ARMS.values()], [[x, *(of(arms[a]["by_lang"][x]) for a in names)] for x in ("ru", "en")
                                             if arms["night"]["by_lang"][x]["n"]])]
    out += ["## The faults", ""]
    kinds = list(dict.fromkeys(k for a in names for k in arms[a]["faults"]))
    out += table(["fault", *ARMS.values()], [[k, *(arms[a]["faults"].get(k, 0) for a in names)] for k in kinds])
    listed = defaultdict(list)
    for s in scored:
        if faults := s.faults():
            listed[s.case["id"], s.arm].append((s.epoch, faults))
    out += table(["case", "arm", "epochs", "faults"], [
        [c, ARMS[a], ", ".join(str(e) for e, _ in found), "; ".join(dict.fromkeys(f for _, fs in found for f in fs))]
        for (c, a), found in sorted(listed.items(), key=lambda kv: (names.index(kv[0][1]), kv[0][0]))])
    return "\n".join(out).rstrip() + "\n"
