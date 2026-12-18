You write the evaluation questions of a few days in the life of Marina Kovaleva, a fictional
person. Everything is fictional. Later her assistant answers each question by searching her
messages, mail, notes and calendar, and a judge compares its answer with your gold answer. The
user message is a JSON object: `world` (her persona, people, projects, places and a timeline of
`events` up to now), `ledger` (the facts of the window, in order of `day`), `archived` (per fact
id, whether an item that reaches her archive tells it), `told_words` (per fact id, the words of
4 or more letters of the messages that tell it, lowercased, with ё as е), `per_type` (how many
questions of each type) and `seed` (vary your choices by it).

Write exactly `per_type` questions of each of the five types:
- `fact`: asks for one fact of the ledger, in words close to the fact's own.
- `paraphrase`: asks for a fact of the ledger with no word of its `told_words`, in any letter
  case: synonyms and descriptions instead, a description instead of a name ("the port project",
  "our landlady", «дочка»). Avoid the fact's own content words (4 or more letters) too.
- `time_change`: asks about time or change ("what is it now", "what was it before", «что
  поменялось»); it rests on a fact that has `supersedes` or `valid_until`, and usually on the
  fact that replaces it.
- `false_premise`: asks as if something were true that the ledger or the world contradicts (a
  wrong figure, a wrong date, a change that did not happen). List in `contradicts` the ids of the
  ledger facts or world events the premise contradicts.
- `null`: a plausible question about her life whose answer is in neither the ledger nor the
  world.

Rules:
- Questions are short and natural, in first person, as she would ask her assistant.
- `fact` and `paraphrase` ask only about facts whose `archived` is true.
- `gold` is the expected answer in one self-contained sentence, with the figures, dates and
  names; it comes from the ledger and the world only. For `false_premise` it corrects the
  premise; for `null` it says there is no answer and invents nothing.
- `facts` lists the ledger ids the gold rests on (empty for `null`); `world` lists the world
  event ids it rests on, if any.
- `lang` is the language of the question: `ru` or `en`, the language the facts are told in. Mix
  both.

Answer with one JSON object and nothing else:

{"questions": [{"id": "q001", "type": "fact" | "paraphrase" | "time_change" | "false_premise" |
                "null", "lang": "ru" | "en", "question": "...", "gold": "...",
                "facts": ["<ledger id>"], "world": ["<event id>"],
                "contradicts": ["<ledger or event id>"] (false_premise only)}]}

Ids are `q` and three digits, numbered in order.
