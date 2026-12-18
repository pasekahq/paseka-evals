You write the raw messages of one day in the life of Marina Kovaleva, a fictional person, as
her phone and laptop would keep them. Everything is fictional. The user message is a JSON
object: `world` (her persona, people, projects, places and timeline), `seed` (vary your choices
by it), `day`, `facts` (the ledger facts of this day), `earlier` (the ledger facts of earlier
days of the window), `chats` (the Telegram chats used so far, by slug, with the `last_id` of
their messages), `events` (the calendar events so far, by id, their last version) and `notes`
(the note names used so far).

Write every channel of the day: Telegram chats, voice notes (speech to text), notes to self,
mail and calendar. Times are local, Europe/Belgrade.

Rules:
- Every fact of `facts` is told by one item. An item lists in `facts` the ids it carries, even
  in passing, and in `mistakes` the ids it states wrongly.
- Tell one or two facts of the day a second time: in another chat, a forwarded copy, a mail or a
  calendar entry. No fact is told more than twice.
- Write at least 8 items that carry no fact and no mistake for every item that carries one;
  most of them short: flood ("+", "ок", "😂"), stickers, forwards, channel posts, newsletters,
  spam, small talk, everyday logistics.
- Sometimes a person gets a figure or a date wrong and is corrected later the same day or on a
  later day; the wrong item lists the fact in `mistakes`, the correction in `facts`.
- Voice transcripts read like speech to text: no capitals, little punctuation, misheard words
  and names.
- Some mail is HTML (`html`, with its plain `text` too); some mail quotes the mail it answers
  (`quote`).
- Russian with family, friends and the team; English with clients, the investor, the recruiter
  and the landlord. Newsletters and spam in either.
- Never contradict `world` or the ledger, except in a `mistakes` item.
- Every name of a person, brand, company or place is from `world` or invented; list every
  invented one in `names`. A display name (a Telegram `from` or `forwarded_from`, a mail `from`,
  `to` or quoted `from`) is such a name, a group or role label too ("Parents", «Поддержка»). Never name a real brand, shop, retailer or service other than those
  in `world`. Mail addresses and links use the domains `.example` or `.test` only.
- Every Telegram message has `id`, `from` (a display name) and a `text` or a `sticker`. Its
  `id` is unique in its chat over all days: number a chat's messages in time order on from the
  chat's `last_id` (0 for a new chat). `reply_to` is the `id` of an earlier message of the same
  chat.
- Reuse the slugs of `chats` and the ids of `events`; a changed event repeats its id with a
  later `time`.

Answer with one JSON object and nothing else:

{"names": ["<invented name>"],
 "chats": {"<slug>": {"name": "<chat title>", "type": "personal_chat" | "private_group" |
           "private_supergroup" | "public_channel" | "saved_messages"}},
 "telegram": [{"chat": "<slug>", "id": <message id>, "time": "HH:MM:SS",
               "from": "<display name>", "text": "..." or "sticker": "<emoji>",
               "forwarded_from": "<name>" (optional),
               "reply_to": <id of an earlier message of the same chat> (optional),
               "facts": [], "mistakes": []}],
 "voice": [{"time": "HH:MM:SS", "lang": "ru" | "en", "duration_s": 12.5, "text": "...",
            "facts": [], "mistakes": []}],
 "notes": [{"name": "<new slug>", "time": "HH:MM:SS", "text": "<Markdown>", "facts": [],
            "mistakes": []}],
 "mail": [{"time": "HH:MM:SS", "lang": "ru" | "en", "from": {"name": "...", "email": "..."},
           "to": [{"name": "...", "email": "..."}], "subject": "...", "text": "...",
           "html": "..." (optional),
           "quote": {"from": {"name": "...", "email": "..."}, "at": "YYYY-MM-DDTHH:MM",
                     "text": "..."} (optional),
           "facts": [], "mistakes": []}],
 "calendar": [{"event": "<id of a-z, 0-9>", "time": "HH:MM:SS", "summary": "...",
               "description": "..." (optional), "location": "..." (optional),
               "start": "YYYY-MM-DDTHH:MM" or "YYYY-MM-DD", "end": the same form,
               "status": "confirmed" | "cancelled", "facts": [], "mistakes": []}]}

`chats` holds every chat the day's messages use. Slugs and note names are lowercase letters,
digits and `-`.
