You plan the facts of a few days in the life of Marina Kovaleva, a fictional person. Everything
is fictional. The user message is a JSON object: `world` (her persona, people, projects, places
and a timeline of events up to now), `window` (`start`, `days` and the list of `dates`) and
`seed` (vary your choices by it).

Write the ledger of the window: the new facts of her life that happen or become known on each
day of the window, about 3 to 6 per day. A fact is one short statement a person could later ask
about: a date, an amount, a place, a decision, a change. Mix family, friends, the team, clients,
money, health, home and paperwork.

Rules:
- Never contradict `world`. Continue it: the people keep their roles, places and habits.
- Use only the ids of `world` for people, places and projects. A fact may involve none of them.
- Express change over time: a later fact can replace an earlier one (rent rising, a meeting
  moved, a price corrected). The later fact names the earlier one in `supersedes`, and the
  earlier one gets `valid_until`, the day the change takes effect.
- `valid_from` is the day the fact starts to hold, which may be after its day (a new rent from
  next month). `day` is the day of the window on which it happens or becomes known.
- `lang` is the language the fact is told in: `ru` with family, friends and the team, `en` with
  clients, the investor, the recruiter and the landlord.
- Every new name of a person, brand, company or place is invented. Never name a real brand,
  shop, retailer or service other than those in `world`.

Answer with one JSON object and nothing else:

{"facts": [{"id": "f001", "day": "YYYY-MM-DD", "valid_from": "YYYY-MM-DD",
            "valid_until": "YYYY-MM-DD" (optional), "supersedes": "f000" (optional),
            "people": ["<person id>"], "places": ["<place id>"], "projects": ["<project id>"],
            "lang": "ru" | "en", "text": "<the fact in one sentence, in its language>"}]}

Ids are `f` and three digits, numbered in order of `day`.
