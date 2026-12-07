"""Rule-based query chunks of a long message (no model, no LLM).

The rules, in order:

1. Split the message (without its quote) into paragraphs at blank lines and into list items at
   lines that start with a bullet or a number; a block longer than ``MAX_BLOCK`` characters is
   split into sentences.
2. Drop chunks with fewer than ``MIN_CONTENT`` content words (words that are neither stop words
   nor filler words of ru or en).
3. The first surviving chunk is always kept: it usually names the topic.
4. Every other chunk scores the number of its distinct content stems, plus ``QUESTION_BONUS`` when
   it holds a question mark and ``REQUEST_BONUS`` when it holds a request word. The best
   ``TOP - 1`` that are not near duplicates of a kept chunk follow the first.
5. Filler words are removed inside each kept chunk before it becomes a query.

Stems come from a small suffix stripper (ru and en), enough for counting and for the Jaccard
similarity of MMR. The production port would use sentencex for segmentation, rust-stemmers
(Snowball ru/en) for stems and the stop words of textprep; the rules stay the same.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_BLOCK = 240
MIN_CONTENT = 3
TOP = 3
QUESTION_BONUS = 2.0
REQUEST_BONUS = 1.0
NEAR_DUPLICATE = 0.6

STOP_RU = set("""
а без более бы был была были было быть в вам вас весь во вот все всё всего всех вы где да даже
для до его ее её если есть еще ещё же за здесь и из или им их к как ко когда кто ли либо мне
может мы на над надо наш не него нее неё нет ни них но ну о об однако он она они оно от очень
по под при с со так также такой там те тем то того тоже той только том ты у уже хотя чего чей
чем что чтобы чье чья эта эти это этого этой этом этот я мой моя моё мое мои твой твоя твои
свой своя свои себя себе меня тебя тебе нам ему ей ими нём нем ней нас вами про через между
после перед потом теперь тут туда сюда тогда всегда иногда сейчас ведь вроде будто разве
лишь нибудь какой какая какие каким какое который которая которые которого которой
""".split())

STOP_EN = set("""
a about above after again against all am an and any are as at be because been before being
below between both but by can did do does doing down during each few for from further had has
have having he her here hers herself him himself his how i if in into is it its itself just me
more most my myself no nor not now of off on once only or other our ours ourselves out over own
same she should so some such than that the their theirs them themselves then there these they
this those through to too under until up very was we were what when where which while who whom
why will with would you your yours yourself yourselves also there's it's i'm i've don't can't
""".split())

FILLER_RU = set("""
ну короче типа вообще кстати слушай смотри давай давайте ок окей ладно блин вот просто
наверное наверно кажется значит итак собственно щас пожалуйста плиз спс спасибо хм эм ага угу
норм ну-ка как-то чего-то что-то вобщем впринципе походу реально прям прямо чуть-чуть
""".split())

FILLER_EN = set("""
ok okay so like basically actually just well um uh hmm yeah yep anyway btw please thanks
thank kinda sorta really literally maybe guess hey
""".split())

REQUEST_RU = ("дай", "сделай", "накидай", "нужно", "нужен", "нужна", "надо", "можешь", "сможешь",
              "расскажи", "подскажи", "проверь", "найди", "напомни", "посмотри", "разберись",
              "заведи", "напиши", "сравни", "предложи", "объясни", "как ", "почему", "зачем",
              "сколько", "когда", "где ", "какой", "какие", "что ")
REQUEST_EN = ("please", "can you", "could you", "would you", "how ", "what ", "why ", "where ",
              "when ", "which ", "need", "should", "find", "check", "tell me", "remind", "compare",
              "explain", "suggest")

WORD = re.compile(r"[0-9A-Za-zА-Яа-яЁё][0-9A-Za-zА-Яа-яЁё'\-_.]*")
BULLET = re.compile(r"^\s*(?:[-*•–—]|\d{1,2}[.)])\s+")
# A sentence ends at . ! ? … (one or more) followed by space and a capital letter, a digit, a
# quote or a bullet. Common abbreviations are protected first.
SENT_END = re.compile(r"(?<=[.!?…])\s+(?=[\"«(\[]?[A-ZА-ЯЁ0-9])")
ABBREV = re.compile(r"\b(т\.е|т\.д|т\.п|т\.к|и\.т\.д|e\.g|i\.e|etc|vs|mr|mrs|dr|ст|г|гг|руб|тыс|млн|см|стр)\.",
                    re.IGNORECASE)

RU_SUFFIXES = sorted("""
иями ями ами ого его ому ему ыми ими ая яя ое ее ые ие ый ий ой ую юю ом ем ах ях ам ям ов ев ей
ться тся ешь ишь ете ите ует уют ают яют ить ать ять еть уть ла ло ли ал ял ил ел ет ит ут ют ат ят
ия ие ий ья ье ью ость ости а я о е ы и у ю ь
""".split(), key=len, reverse=True)
EN_SUFFIXES = ("ingly", "edly", "ing", "ies", "ied", "ed", "es", "ly", "s")


def tokens(text: str) -> list[str]:
    """Lower-cased word tokens; dots and dashes trimmed at the ends."""
    return [t.strip(".-_'").lower() for t in WORD.findall(text) if t.strip(".-_'")]


def is_cyrillic(word: str) -> bool:
    return any("а" <= ch <= "я" or ch == "ё" for ch in word)


def stem(word: str) -> str:
    """A crude stem: the longest known suffix stripped while at least 3 letters remain."""
    w = word.lower().replace("ё", "е")
    if is_cyrillic(w):
        for s in RU_SUFFIXES:
            if w.endswith(s) and len(w) - len(s) >= 3:
                return w[: -len(s)]
        return w
    for s in EN_SUFFIXES:
        if w.endswith(s) and len(w) - len(s) >= 3:
            return w[: -len(s)]
    return w


def is_content(word: str) -> bool:
    w = word.lower()
    if len(w) < 2 and not w.isdigit():
        return False
    return w not in STOP_RU and w not in STOP_EN and w not in FILLER_RU and w not in FILLER_EN


def content_words(text: str) -> list[str]:
    return [t for t in tokens(text) if is_content(t)]


def content_stems(text: str) -> set[str]:
    return {stem(t) for t in content_words(text)}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def strip_fillers(text: str) -> str:
    """The text without filler words (ru and en) and without repeated spaces or punctuation."""
    out = []
    for raw in re.split(r"(\s+)", text):
        bare = raw.strip(".,!?;:()«»\"'").lower()
        if bare and (bare in FILLER_RU or bare in FILLER_EN):
            continue
        out.append(raw)
    s = "".join(out)
    s = re.sub(r"\s+([,.!?;:])", r"\1", s)
    s = re.sub(r"^[\s,.;:—-]+", "", s)
    s = re.sub(r"[,;:]{2,}", ",", s)
    return re.sub(r"\s{2,}", " ", s).strip()


def sentences(block: str) -> list[str]:
    protected = ABBREV.sub(lambda m: m.group(0).replace(".", "\x00"), block)
    parts = SENT_END.split(protected)
    return [p.replace("\x00", ".").strip() for p in parts if p.strip()]


def blocks(text: str) -> list[str]:
    """Paragraphs and list items; a long block becomes its sentences."""
    out: list[str] = []
    for para in re.split(r"\n\s*\n", text.strip()):
        items: list[str] = []
        for line in para.splitlines():
            line = line.rstrip()
            if not line.strip():
                continue
            if BULLET.match(line) or not items:
                items.append(BULLET.sub("", line).strip())
            else:
                items[-1] += " " + line.strip()
        for item in items:
            if len(item) > MAX_BLOCK:
                out.extend(sentences(item))
            elif item:
                out.append(item)
    return out


def has_request(text: str) -> bool:
    low = " " + text.lower() + " "
    return any(m in low for m in REQUEST_RU) or any(m in low for m in REQUEST_EN)


@dataclass
class Chunk:
    """One piece of a message and the rule score that ranked it."""
    text: str
    query: str
    position: int
    score: float
    stems: set[str] = field(default_factory=set)


def candidates(text: str, max_chunks: int = 12) -> list[Chunk]:
    """Every chunk that passes the content-word floor, in message order, at most ``max_chunks``."""
    out: list[Chunk] = []
    for i, b in enumerate(blocks(text)):
        words = content_words(b)
        if len(words) < MIN_CONTENT:
            continue
        stems = {stem(w) for w in words}
        score = float(len(stems))
        if "?" in b:
            score += QUESTION_BONUS
        if has_request(b):
            score += REQUEST_BONUS
        query = strip_fillers(b) or b
        out.append(Chunk(text=b, query=query, position=i, score=score, stems=stems))
        if len(out) >= max_chunks:
            break
    return out


def select(chunks: list[Chunk], top: int = TOP, key=None) -> list[Chunk]:
    """The first chunk, then the best others by ``key`` (rule score by default) that are not near
    duplicates of a kept one; at most ``top``."""
    if not chunks:
        return []
    key = key or (lambda c: c.score)
    kept = [chunks[0]]
    for c in sorted(chunks[1:], key=lambda c: (-key(c), c.position)):
        if len(kept) >= top:
            break
        if any(jaccard(c.stems, k.stems) >= NEAR_DUPLICATE for k in kept):
            continue
        kept.append(c)
    return kept


def rule_chunks(text: str, top: int = TOP) -> list[Chunk]:
    """Variant 3's queries: :func:`select` over :func:`candidates`."""
    return select(candidates(text), top)
