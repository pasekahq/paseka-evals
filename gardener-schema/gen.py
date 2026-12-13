"""Generate the synthetic sessions of the gardener's stage c eval: short notes and dialogues of a
fictional owner, 2 or 3 messages each, written by a model through the qb gateway.

    python3 -I gen.py OUT.jsonl CALLS [ROUTE] [WORKERS] [library]

Each call writes 2 sessions for one fictional owner, one language and four shapes. The shapes
and themes aim at the two failures of issue d96e37a0200050bbe270: numbering inside the text
(lists, pasted chat lines with their own [n], "item 7 of the note") that a model may take for a
message number, and facts that go stale but fit none of the prompt's 12 ttl_kind values.
Every name, place and number is invented. Resumable: calls already in OUT are skipped.
"""
import json
import os
import random
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gw  # noqa: E402

OWNERS = [
    # (language, owner, context)
    ('ru', 'Марина Голубева', 'живёт в Лимассоле (вымышленный район Агиос-Феодорос), бухгалтер на удалёнке, муж Артём, дочь Соня 9 лет, кот Пломбир'),
    ('ru', 'Ильдар Сафин', 'живёт в Казани, инженер-сметчик, разведён, сын Тимур 14 лет живёт с матерью, ищет новую работу'),
    ('ru', 'Ольга Верещагина', 'переехала в Белград полгода назад, UX-дизайнер, ждёт ВНЖ, мама Нина Петровна в Самаре болеет'),
    ('ru', 'Денис Корнилов', 'Тбилиси, бариста и фотограф, снимает квартиру с другом Гошей, копит на машину'),
    ('ru', 'Екатерина Лаптева', 'Ереван, преподаватель английского онлайн, беременна вторым, муж Саша, сын Миша 4 года'),
    ('ru', 'Павел Михеев', 'Новосибирск, мастер по ремонту техники, дача под Бердском, мама и тёща живут рядом'),
    ('ru', 'Алина Шарипова', 'Алматы, студентка магистратуры и стажёр в банке, бегает полумарафоны, парень Руслан'),
    ('ru', 'Григорий Лосев', 'Пафос, пенсионер-яхтсмен, вдовец, две взрослые дочери в Москве и Берлине, принимает много лекарств'),
    ('en', 'Nadia Okafor', 'lives in Leeds, paediatric nurse on rotating shifts, partner Femi, twin boys aged 6, allotment garden'),
    ('en', 'Tomasz Brenner', 'moved to Lisbon on a digital nomad visa, backend developer, learning Portuguese, dog called Biscuit'),
    ('en', 'Grace Whitfield', 'Auckland, runs a small pottery studio, mother Joan in a care home, saving for a kiln'),
    ('en', 'Marcus Delaney', 'Denver, high-school chemistry teacher, coaches the robotics club, recovering from knee surgery'),
    ('en', 'Priya Raman', 'Toronto, product manager on parental leave, husband Arjun, baby Meera 5 months, in-laws visiting'),
    ('en', 'Owen Llewellyn', 'Cardiff, freelance sound engineer, renovating a terraced house, girlfriend Carys, two cats'),
    ('en', 'Sofia Lindqvist', 'Malmo, PhD student in marine biology, part-time job at an aquarium, on a waiting list for a flat'),
    ('en', 'Hector Alvarado', 'Austin, food-truck owner, divorced, daughter Lucia at college, managing type 2 diabetes'),
]

SHAPES = {
    'notes2': 'two messages from the owner (who=user), each a long personal note of 2200-3400 characters, '
              'mostly numbered lists ("1.", "2)", "(3)", "#4") with sub-points; the second note continues the '
              'first and refers to its items by number ("see item 6 above", "п. 4 из первой заметки").',
    'notes3': 'three messages from the owner (who=user): a long note of 2200-3400 characters with a numbered '
              'list of 12-20 items, a second note of 1500-3000 characters with another numbered list, and a '
              'short third addendum (300-700 characters) correcting items by number ("в п. 9 ошибка", '
              '"items 3 and 11 changed").',
    'pasted': 'two messages: the owner (who=user) pastes 2400-3400 characters of an excerpt of another chat or '
              'log with its own numbering and times, lines like "[14] 2026-03-02 09:15 Lena: ..." or '
              '"#7 (12.03) ...", with a few lines of their own comment; then the assistant (who=assistant) '
              'replies with a numbered summary of 1200-2500 characters that cites the pasted lines by their '
              'numbers ("as in [17]", "see #9").',
    'dialog3': 'three messages: the owner (who=user) writes 1500-3000 characters with a numbered list of '
               'what changed in their life lately; the assistant (who=assistant) answers 1200-2500 characters '
               'with a numbered checklist that reports what it recorded or arranged; the owner (who=user) '
               'confirms in 300-900 characters and corrects some points by their numbers.',
    'journal': 'two messages from the owner (who=user): a dated journal page of 2400-3400 characters with '
               'entries numbered by day or by event ("12/03 #1", "Day 5", "Запись 7"), and a second message '
               'of 1200-2800 characters with a numbered to-do and status list that refers back to the '
               'entries by number.',
}

# A second set, run apart (call ids from 500): notes exported from a notes library, each with a
# front matter of its own metadata (status, review dates, a kind of note, how long it holds) that
# a model may copy into ttl_kind.
EXTRA_SHAPES = {
    'library': 'two or three messages from the owner (who=user), each one note exported from their notes '
               'app as Markdown with a front matter block between --- lines holding fields such as title, '
               'tags, status (draft/active/expired/temporary), type, kind, valid_until, review_by, '
               'expires_in, relevance or ttl in the app\'s own free-form words (e.g. "ttl: until the '
               'course ends", "kind: temporary", "relevance: this season"); the body has 1200-3000 '
               'characters with numbered lists and headings, some items marked as outdated or updated.',
}

THEMES = [
    'medication names and current doses, a changed dose, a course that ends on a date',
    'residence permit or visa application: status, case number, the next appointment, documents still missing',
    'job search: interviews in progress, offers with salary, a test task deadline, a recruiter\'s name',
    'a subscription, gym or club membership: current status, freeze, renewal date, membership number',
    'a car: mileage, the next service, insurance valid until a date, a repair in progress at a garage',
    'a child\'s school: current grades, the class teacher, a club schedule this term, an exam date',
    'a pet\'s health: weight, a vet course of treatment, vaccinations due, a special diet for now',
    'a flat renovation: what is done, what is in progress, a contractor\'s name and phone, the budget left',
    'money lent to or borrowed from a friend, an instalment plan, what is still owed and by when',
    'a trip: booked flights and hotels with booking codes, check-in times, a rental car, a visa on arrival',
    'current weight, a training plan for the next weeks, a race registration, a current injury',
    'a project at work: its current stage, the team lead, a deadline, a blocked task',
    'a waiting list or queue: the position number, the expected date, the clinic or office',
    'a rental contract: rent, deposit, the landlord\'s name, the end date, a planned move',
    'a relative\'s health and hospital stay: ward, doctor, discharge date, who visits when',
    'a parcel or a delivery: tracking state, the expected date, a pickup point',
    'a language course: current level, the teacher, the exam registration, homework due',
    'sleep and mood tracking this month, a therapist\'s appointments, a current routine',
    'a home internet or utility contract: the tariff, the contract number, a technician\'s visit, a disputed bill',
    'tax filing: the current status, an accountant, a refund expected, a document deadline',
    'a warranty claim or a repair: the item, the service centre, the ticket number, the status',
    'a new phone or laptop: the model, its settings, the old one sold to whom, a trade-in still pending',
    'a friend\'s wedding or a family event: the date, who brings what, gifts, the dress code, transport',
    'a temporary guest staying over: who, until when, where they sleep, food preferences',
]


def brief(language, owner, context, shapes, themes):
    lang = 'Russian' if language == 'ru' else 'English'
    lines = [
        'Write synthetic test data for a personal assistant\'s memory extractor. Everything is fiction: '
        'the people, places, companies, phone numbers, booking codes and dates are invented (no real '
        'brands or public figures; phone numbers in the +000 or 555 style).',
        f'The owner is {owner}: {context}. Write in {lang}, as this owner writes notes to their assistant: '
        'informal, dense with concrete details, abbreviations, half-sentences, dates in mixed formats.',
        'Write 2 sessions. Each session holds 2 or 3 messages as described by its shape. Every session '
        'must state 12 to 25 concrete facts about the owner, their people, places, items and plans, '
        'many of them true only for a while (a status, a current dose, a booking, a "for now", a '
        'position in a queue, a temporary arrangement), mixed with lasting ones (birthdays, addresses, '
        'preferences, relationships). Make numbering inside the text frequent and varied: numbered lists, '
        'bracketed numbers like [3] or [12], "п. 4", "#7", "item 9", "запись 15", times like "14:05", '
        'references to earlier items by their number. Some lists should run past 10 items.',
        'Do not explain anything and do not mention that this is a test.',
    ]
    for n, (shape, theme) in enumerate(zip(shapes, themes), 1):
        lines.append(f'Session {n}: shape: {SHAPES.get(shape) or EXTRA_SHAPES[shape]} Main theme: {theme}; add one or two side topics of your choice.')
    lines.append('Answer with one JSON object and nothing else: {"sessions":[{"title":"short slug",'
                 '"messages":[{"who":"user","text":"..."},...]},...]} with the 2 sessions in order.')
    return '\n\n'.join(lines)


def plan(calls, seed=20261213, extra=None):
    rng = random.Random(seed if extra is None else seed + 1)
    out = []
    for i in range(calls):
        if extra is not None:
            owner = OWNERS[i % len(OWNERS)]
            out.append({'call': 500 + i, 'language': owner[0], 'owner': owner[1], 'context': owner[2],
                        'shapes': [extra, extra], 'themes': rng.sample(THEMES, 2)})
            continue
        # Every second call is Russian; owners rotate within the language.
        pool = [o for o in OWNERS if o[0] == ('ru' if i % 2 == 0 else 'en')]
        owner = pool[(i // 2) % len(pool)]
        shapes = [rng.choice(list(SHAPES)) for _ in range(2)]
        themes = rng.sample(THEMES, 2)
        out.append({'call': i, 'language': owner[0], 'owner': owner[1], 'context': owner[2],
                    'shapes': shapes, 'themes': themes})
    return out


def main():
    out_path, calls = sys.argv[1], int(sys.argv[2])
    route = sys.argv[3] if len(sys.argv) > 3 else 'claude-large'
    workers = int(sys.argv[4]) if len(sys.argv) > 4 else 3
    extra = sys.argv[5] if len(sys.argv) > 5 else None
    done = set()
    try:
        with open(out_path, encoding='utf-8') as f:
            for line in f:
                done.add(json.loads(line)['call'])
    except FileNotFoundError:
        pass
    lock = threading.Lock()

    def one(p):
        if p['call'] in done:
            return
        for attempt in range(4):
            if attempt >= 2:  # a refused brief gets other themes
                p = dict(p, themes=random.Random(p['call'] * 10 + attempt).sample(THEMES, 2))
            prompt = brief(p['language'], p['owner'], p['context'], p['shapes'], p['themes'])
            r = gw.turn(route, 'You write realistic synthetic test data. Answer with JSON only.',
                        [('user', prompt)], 32000, f"gen-{p['call']}-{attempt}",
                        session_key='gardener-eval-gen')
            text = r['text'].strip()
            if text.startswith('```'):
                text = text.split('\n', 1)[1].rsplit('```', 1)[0]
            try:
                sessions = json.loads(text)['sessions']
                assert len(sessions) == 2 and all(2 <= len(s['messages']) <= 3 for s in sessions)
            except Exception as e:  # noqa: BLE001 - a bad generation is retried
                print(f"call {p['call']} attempt {attempt}: {r['error'] or e} stop={r['stop']} usage={r['usage']} "
                      f"head={r['text'][:120]!r} tail={r['text'][-80:]!r}", file=sys.stderr, flush=True)
                continue
            rec = dict(p, sessions=sessions, usage=r['usage'], model=r['model'])
            with lock, open(out_path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(rec, ensure_ascii=False) + '\n')
            print(f"call {p['call']} ok", file=sys.stderr, flush=True)
            return

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, plan(calls, extra=extra)))


if __name__ == '__main__':
    main()
