# Brief: write needle documents and questions for a synthetic personal corpus

You are generating evaluation data for a personal-assistant retrieval system (search over the
owner's own mail, chats and notes). Everything is fictional. Read `world.json` in this directory:
a persona (Марина Ковалёва), the people, projects, places and a timeline of events.

You get a slice of event ids. For EACH event in your slice write:

## 1. Documents (2 or 3 per event, different types)
Types: `chat` (a Telegram conversation of one day, lines like `Артём: ...`), `email`, `note`
(a short note to self), `calendar` (an event entry with time/place/notes), `doc` (a contract
excerpt, invoice, receipt, medical note, meeting minutes).
- Each document carries the event's facts (numbers, names, dates, places) naturally, 40 to 200
  words, the way real people write: abbreviations, small talk, typos sometimes, other topics mixed
  in. Mention other people/projects from `world.json` in passing where natural, so documents
  about the same people are similar to each other (hard negatives).
- Language: chats with family, friends and the team are written in Russian; email with
  clients/investor/recruiter (James, Priya, Mark, Sara, Tom) is originally English. Give BOTH
  versions of every document: `text_ru` and `text_en` (a faithful natural translation of the
  same document), and mark the original in `lang_orig`.
- Never contradict `world.json`. You may add small consistent details (times, small talk).

## 2. Questions (2 or 3 per event)
Questions the owner would ask her assistant, in first person, short and natural
("когда мы подписали аренду?", "how much did I pay for the timing belt?"). Each question has
`q_ru` and `q_en` (the same question in both languages) and a `category`:
- `exact`: reuses the key words of the gold document in the same form.
- `morph`: the same key words in different grammatical forms (case, number, tense, derivation:
  «аренда» vs «арендовали», "renting" vs "rent").
- `paraphrase`: asks the same thing with NO shared content words with the gold document except
  proper names (synonyms, descriptions: «сколько отдали за машину» for a doc saying «купили
  Škoda за 11 500 €»).
- `temporal`: about time or change ("when was the last time...", «что поменялось после...»,
  «сколько платим сейчас»), answerable from the gold document(s).
Aim for roughly 25% exact, 25% morph, 30% paraphrase, 20% temporal over your slice.
`gold` lists the doc_ids that answer the question (usually one; two when the answer needs both).
The question must be answerable from the gold docs and NOT from any other doc you wrote.

Also write 6 questions with `category: "none"` and `gold: []`: plausible questions about this
persona whose answer is NOT in any document (e.g. a fact never mentioned).

## Output (JSON Lines, UTF-8, one object per line), to the two files named in your task
Documents file:
{"doc_id": "<event>-<n>", "event": "<event id>", "type": "chat|email|note|calendar|doc",
 "date": "YYYY-MM-DD", "lang_orig": "ru|en", "title_ru": "...", "text_ru": "...",
 "title_en": "...", "text_en": "..."}
Questions file:
{"qid": "<event>-q<n>" (or "none-<slice>-<n>"), "category": "exact|morph|paraphrase|temporal|none",
 "q_ru": "...", "q_en": "...", "gold": ["<doc_id>", ...]}

Write the files with your file-writing tool, then validate them: every line parses as JSON, every
gold id exists in your documents file. Report only: the number of documents, questions per
category, and any event you could not cover. Do not paste the data into your reply.
