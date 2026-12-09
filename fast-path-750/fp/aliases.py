"""Entity-first recall (#650): an alias dictionary over the garden's person entities and a
deterministic entity card. No embedder is needed to match; the card can be ordered by recency or
by the cosine of the message vector the hybrid search computes anyway.

Name forms: a reference list of given names with their diminutive and Latin forms (a file, see
``NAMES_FILE``), inflections through pymorphy3 lemmas, a rule transliteration for Latin spellings, and
logins and e-mail addresses found in the entity's own facts."""
from __future__ import annotations

import os
import re
from collections import defaultdict

import numpy as np

# canonical<TAB>forms (lower case), one given name per line: a reference list of given names with
# their diminutive and Latin forms. The repo ships a tiny example (``fixtures/names_example.tsv``);
# point FP_NAMES at a full list to use one.
NAMES_FILE = os.environ.get("FP_NAMES") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fixtures", "names_example.tsv")


def load_names(path: str) -> dict[str, str]:
    out = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip() and not line.startswith("#"):
                canon, _, forms = line.rstrip("\n").partition("\t")
                out[canon.strip()] = forms.strip()
    return out


NAMES = load_names(NAMES_FILE)

_TR = [("shch", "щ"), ("sch", "щ"), ("yo", "ё"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"), ("ch", "ч"),
       ("sh", "ш"), ("yu", "ю"), ("ya", "я"), ("ye", "е"), ("a", "а"), ("b", "б"), ("v", "в"),
       ("g", "г"), ("d", "д"), ("e", "е"), ("z", "з"), ("i", "и"), ("y", "ы"), ("k", "к"), ("l", "л"),
       ("m", "м"), ("n", "н"), ("o", "о"), ("p", "п"), ("r", "р"), ("s", "с"), ("t", "т"), ("u", "у"),
       ("f", "ф"), ("h", "х"), ("c", "к"), ("j", "й"), ("w", "в"), ("x", "кс"), ("q", "к")]


def translit(word: str) -> str:
    w, out, i = word.lower(), "", 0
    while i < len(w):
        for lat, cyr in _TR:
            if w.startswith(lat, i):
                out += cyr
                i += len(lat)
                break
        else:
            out += w[i]
            i += 1
    return out


FORM2CANON: dict[str, str] = {}
for canon, forms in NAMES.items():
    FORM2CANON[canon] = canon
    FORM2CANON[canon.replace("ё", "е")] = canon
    for f in forms.split():
        FORM2CANON.setdefault(f.replace("ё", "е"), canon)

TOKEN = re.compile(r"[@\w][\w.\-@]*\w|\w", re.U)
EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+")
LOGIN = re.compile(r"(?:@|github\.com/|логин[:\s]+|login[:\s]+|username[:\s]+)([A-Za-z0-9][A-Za-z0-9_.\-]{2,38})", re.I)


class Morph:
    def __init__(self):
        import pymorphy3
        self.m = pymorphy3.MorphAnalyzer()
        self.cache: dict[str, list] = {}

    def parses(self, word: str):
        w = word.lower().replace("ё", "е")
        if w not in self.cache:
            self.cache[w] = self.m.parse(w)[:4] if re.search("[а-я]", w) else []
        return self.cache[w]


def name_keys(word: str, morph: Morph, strict: bool = True) -> set[str]:
    """Name keys of one token: canonical given names (diminutives and Latin forms folded),
    surname lemmas, and unknown capitalised words as they are (nicknames, rare surnames).
    ``strict`` (message side) keeps a lower-case or sentence-initial common word out unless its
    best parse is a name."""
    keys: set[str] = set()
    w = word.lower().replace("ё", "е")
    forms = [w]
    if re.fullmatch(r"[a-z\-]+", w):
        if w in FORM2CANON:
            keys.add(FORM2CANON[w])
        forms.append(translit(w))
    cap = word[:1].isupper()
    for f in forms:
        if f in FORM2CANON:
            keys.add(FORM2CANON[f])
        ps = morph.parses(f)
        if not ps:
            continue
        top = ps[0]
        for i, p in enumerate(ps):
            tag = str(p.tag)
            nf = p.normal_form.replace("ё", "е")
            if "Name" in tag and (i == 0 or not strict or cap):
                keys.add(FORM2CANON.get(nf, nf))
            elif "Surn" in tag and (cap or not strict):
                keys.add(nf)
            elif cap and nf in FORM2CANON:
                # a listed diminutive the analyser takes for a common noun ("Златки" -> "златка")
                keys.add(FORM2CANON[nf])
        if cap and len(f) >= 4 and not any(p.is_known for p in ps):
            keys.add(f)
        if not strict and cap and len(f) >= 4 and "Name" not in str(top.tag) and not keys:
            keys.add(top.normal_form.replace("ё", "е"))
    return keys


def canon_keys(word: str, morph: Morph) -> set[str]:
    return name_keys(word, morph, strict=True)


class AliasIndex:
    """Alias -> person entities. ``exclude`` names entity names (e.g. the owner's own) never matched."""

    def __init__(self, snap, morph: Morph, exclude: set[str] = frozenset(), min_len: int = 3):
        self.snap, self.morph = snap, morph
        self.key2ent: dict[str, set[str]] = defaultdict(set)   # name keys (given names, surnames)
        self.exact2ent: dict[str, set[str]] = defaultdict(set)  # logins, e-mails (exact, lower case)
        self.ent_first: dict[str, set[str]] = {}
        self.ent_rest: dict[str, set[str]] = {}
        excl = {e.lower() for e in exclude}
        for e in snap.entities.values():
            if e["kind"] != "person" or e["merged_into"] or e["name"].lower() in excl:
                continue
            if not snap.by_entity.get(e["id"]):
                continue
            words = [w for w in re.findall(r"\w+", e["name"]) if len(w) >= 2]
            if not words:
                continue
            firsts, rest = set(), set()
            for i, w in enumerate(words):
                ks = {k for k in name_keys(w, morph, strict=False) if len(k) >= min_len or k in NAMES}
                if i == 0 or any(k in NAMES for k in ks):
                    firsts |= ks
                else:
                    rest |= ks
            self.ent_first[e["id"]], self.ent_rest[e["id"]] = firsts, rest
            for k in firsts | rest:
                self.key2ent[k].add(e["id"])
            for fid in snap.by_entity[e["id"]]:
                t = snap.facts[fid].text
                for m in EMAIL.findall(t):
                    self.exact2ent[m.lower().rstrip(".")].add(e["id"])
                for m in LOGIN.findall(t):
                    if not m.lower() in FORM2CANON:
                        self.exact2ent[m.lower().rstrip(".")].add(e["id"])
        # a login or address shared by many entities identifies nobody
        self.exact2ent = {k: v for k, v in self.exact2ent.items() if len(v) <= 2}

    def match(self, text: str) -> dict[str, float]:
        """Entity id -> match strength for a message: 3 a login/e-mail, 2 given name + surname,
        1 a given name or surname alone."""
        toks = TOKEN.findall(text)
        hits: dict[str, float] = defaultdict(float)
        keys_seen: set[str] = set()
        for t in toks:
            tl = t.lower().strip("@.")
            if tl in self.exact2ent:
                for e in self.exact2ent[tl]:
                    hits[e] = max(hits[e], 3.0)
            if len(t) >= 2 and t[0].isalpha():
                keys_seen |= name_keys(t, self.morph, strict=True)
        for e, firsts in self.ent_first.items():
            f_hit = bool(firsts & keys_seen)
            r_hit = bool(self.ent_rest[e] & keys_seen)
            if f_hit and r_hit:
                hits[e] = max(hits[e], 2.0)
            elif f_hit or r_hit:
                hits[e] = max(hits[e], 1.0)
        return dict(hits)

    def groups(self, hits: dict[str, float]) -> list[list[str]]:
        """Matched entities grouped by the key they matched on (namesakes share a group)."""
        by_first = defaultdict(list)
        for e in hits:
            key = tuple(sorted(self.ent_first.get(e, set()) & set(NAMES))) or (e,)
            by_first[key].append(e)
        return list(by_first.values())


def card(snap, ents: list[str], n: int, qvec: np.ndarray | None = None, vecs: dict | None = None,
         order: str = "cosine") -> list[str]:
    """Up to ``n`` current facts of ``ents``: by cosine to ``qvec`` or the most recent first."""
    fids = [f for e in ents for f in snap.by_entity.get(e, [])]
    if order == "cosine" and qvec is not None and vecs is not None:
        scored = [(float(vecs[f] @ qvec) if f in vecs else -1.0, f) for f in fids]
        scored.sort(reverse=True)
    else:
        scored = sorted(((snap.facts[f].observed_at, f) for f in fids), reverse=True)
    return [f for _, f in scored[:n]]
