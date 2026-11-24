"""Template filler for the synthetic personal corpus: mundane chats, mails and notes about the same
people and places as world.json, in parallel ru/en, deterministic by seed. Stdlib only.

usage: python3 -I filler.py WORLD.json N OUT.jsonl [SEED]
"""
import datetime as dt
import json
import random
import sys

world = json.load(open(sys.argv[1], encoding="utf-8"))
N = int(sys.argv[2])
rng = random.Random(int(sys.argv[4]) if len(sys.argv) > 4 else 7)

P = {p["id"]: p for p in world["people"]}
family = ["artem", "sonya", "leva", "mama", "dina", "lena_k", "papa"]
team = ["gleb", "nastya", "timur", "kate", "pavel", "ivan", "olga", "alisa"]
clients = ["james", "priya", "mark", "tom", "sara"]
projects = ["Dockside", "CareNote", "Ветрогон"]
proj_en = {"Dockside": "Dockside", "CareNote": "CareNote", "Ветрогон": "Vetrogon"}
places = [("коворкинг", "the coworking"), ("кафе на углу", "the corner cafe"), ("садик", "the kindergarten"),
          ("школа", "school"), ("Икея", "IKEA"), ("Макси", "Maxi"), ("рынок Калениќ", "Kalenić market"),
          ("аптека", "the pharmacy"), ("почта", "the post office"), ("парк Ташмайдан", "Tašmajdan park")]
times = ["9:30", "10:00", "11:15", "12:00", "13:30", "15:00", "16:45", "18:00", "19:30"]
days_ru = ["завтра", "в понедельник", "во вторник", "в среду", "в четверг", "в пятницу", "на выходных", "сегодня вечером"]
days_en = ["tomorrow", "on Monday", "on Tuesday", "on Wednesday", "on Thursday", "on Friday", "at the weekend", "tonight"]

FAMILY_RU = [
    "{a}: купи молоко и хлеб, если будешь мимо {pl}",
    "{a}: я задержусь, начинайте ужинать без меня",
    "{a}: кто заберёт {kid} {day}?",
    "{a}: напомни про оплату интернета, опять пришло письмо",
    "{a}: смотри какая погода, может в {pl2} сходим {day}",
    "{a}: созвонимся {day} в {t}? хочу обсудить отпуск",
    "{a}: скинь фотки с выходных",
    "{a}: у {kid} опять сопли, может дома оставить",
    "{a}: я на связи, пиши если что",
    "{a}: не забудь зарядку, она на кухне",
    "{a}: заказала продукты на завтра, доставка с {t}",
    "{a}: надо бы записаться к врачу, всё откладываю",
]
FAMILY_EN = [
    "{a}: get milk and bread if you pass {pl}",
    "{a}: I'll be late, start dinner without me",
    "{a}: who picks up {kid} {day}?",
    "{a}: remind me to pay the internet bill, another email came",
    "{a}: look at the weather, maybe {pl2} {day}",
    "{a}: call {day} at {t}? I want to talk about the holiday",
    "{a}: send the photos from the weekend",
    "{a}: {kid} has a runny nose again, maybe keep them home",
    "{a}: I'm around, text me if anything",
    "{a}: don't forget the charger, it's in the kitchen",
    "{a}: ordered groceries for tomorrow, delivery from {t}",
    "{a}: I should book a doctor, keep putting it off",
]
TEAM_RU = [
    "{a}: по {proj} задеплоил фикс, проверьте плиз",
    "{a}: созвон по {proj} переносим на {t}",
    "{a}: кто ревьюит мой PR? там мелочь",
    "{a}: у меня {day} отгул, если что пишите в телегу",
    "{a}: стенд {proj} опять лежит, смотрю",
    "{a}: скинь доки по {proj}, не могу найти",
    "{a}: давайте ретро {day}, накопилось",
    "{a}: тесты на CI красные, вроде флаки",
    "{a}: оценка задачи по {proj} — дня три",
    "{a}: синк {day} в {t}, повестка в доке",
    "{a}: клиент просит демо {day}, успеваем?",
    "{a}: обновил зависимости, пересоберите локально",
]
TEAM_EN = [
    "{a}: deployed the fix for {proj}, please check",
    "{a}: moving the {proj} call to {t}",
    "{a}: who reviews my PR? it's tiny",
    "{a}: I'm off {day}, ping me in Telegram if needed",
    "{a}: the {proj} staging is down again, looking",
    "{a}: send the {proj} docs, can't find them",
    "{a}: let's do a retro {day}, a lot piled up",
    "{a}: CI tests are red, looks flaky",
    "{a}: estimate for the {proj} task is about three days",
    "{a}: sync {day} at {t}, agenda in the doc",
    "{a}: the client wants a demo {day}, can we make it?",
    "{a}: bumped dependencies, rebuild locally",
]
MAIL_EN = [
    ("Re: {proj} weekly", "Hi Marina,\n\nThanks for the update. Could we move our weekly to {day} at {t}? "
     "Also, please share the latest build notes for {proj}.\n\nBest,\n{c}"),
    ("{proj}: next steps", "Hi team,\n\nGreat progress this week. Let's review the open items {day}. "
     "I'll send the agenda before the call.\n\nRegards,\n{c}"),
    ("Invoice question", "Hi Marina,\n\nQuick question on the last invoice: can you split hours by "
     "workstream? Our finance team asked for it.\n\nThanks,\n{c}"),
    ("Coffee {day}?", "Hi Marina,\n\nI'm in town {day}. Coffee at {t}? No agenda, just catching up.\n\n{c}"),
    ("Re: {proj} roadmap", "Thanks Marina, the roadmap looks fine. One concern: timelines for Q{q}. "
     "Can we discuss {day}?\n\n{c}"),
]
MAIL_RU = [
    ("Re: еженедельный созвон {proj}", "Привет, Марина!\n\nСпасибо за апдейт. Можем перенести наш еженедельный "
     "созвон на {day} в {t}? И пришли, пожалуйста, свежие заметки к сборке {proj}.\n\nВсего доброго,\n{c}"),
    ("{proj}: следующие шаги", "Привет, команда!\n\nОтличный прогресс за неделю. Давайте пройдёмся по открытым "
     "вопросам {day}. Повестку пришлю до созвона.\n\nС уважением,\n{c}"),
    ("Вопрос по счёту", "Привет, Марина!\n\nКороткий вопрос по последнему счёту: можно разбить часы по "
     "направлениям? Наша бухгалтерия попросила.\n\nСпасибо,\n{c}"),
    ("Кофе {day}?", "Привет, Марина!\n\nЯ буду в городе {day}. Кофе в {t}? Без повестки, просто поболтать.\n\n{c}"),
    ("Re: роадмап {proj}", "Спасибо, Марина, роадмап нормальный. Одно сомнение: сроки на {q}-й квартал. "
     "Обсудим {day}?\n\n{c}"),
]
NOTE_RU = ["купить: {items}", "позвонить {who} {day}", "идея для {proj}: {idea}", "не забыть: {idea}",
           "прочитать статью про {topic}", "записать {kid} на {act}"]
NOTE_EN = ["buy: {items}", "call {who} {day}", "idea for {proj}: {idea}", "don't forget: {idea}",
           "read the article about {topic}", "sign {kid} up for {act}"]
ITEMS = [("батарейки, скотч, лампочки", "batteries, tape, light bulbs"), ("кофе, овсянка, яблоки", "coffee, oats, apples"),
         ("подарок учительнице", "a present for the teacher"), ("корм для кота соседей", "food for the neighbours' cat"),
         ("новые кроссовки детям", "new sneakers for the kids")]
IDEAS = [("сделать онбординг короче", "make onboarding shorter"), ("переписать экспорт в CSV", "rewrite the CSV export"),
         ("уведомления по расписанию", "scheduled notifications"), ("продлить страховку", "renew the insurance"),
         ("проверить бэкапы", "check the backups")]
TOPICS = [("Go и дженерики", "Go generics"), ("выгорание", "burnout"), ("налоги в Сербии", "taxes in Serbia"),
          ("сон у детей", "children's sleep"), ("SQLite в проде", "SQLite in production")]
ACTS = [("плавание", "swimming"), ("шахматы", "chess"), ("рисование", "drawing"), ("английский", "English lessons")]


def nm(pid, lang):
    p = P[pid]
    return (p["name"].split()[0] if lang == "ru" else p["en"].split()[0])


def date():
    start = dt.date(2016, 1, 1)
    return (start + dt.timedelta(days=rng.randrange((dt.date(2026, 11, 20) - start).days))).isoformat()


def chat(pool, tr, te, title_ru, title_en):
    lines_ru, lines_en = [], []
    for _ in range(rng.randint(3, 7)):
        who = rng.choice(pool + ["me"])
        kid = rng.choice(["sonya", "leva"])
        pl = rng.choice(places)
        pl2 = rng.choice(places)
        i = rng.randrange(len(tr))
        di = rng.randrange(len(days_ru))
        t = rng.choice(times)
        proj = rng.choice(projects)
        a_ru = "Марина" if who == "me" else nm(who, "ru")
        a_en = "Marina" if who == "me" else nm(who, "en")
        lines_ru.append(tr[i].format(a=a_ru, pl=pl[0], pl2=pl2[0], kid=nm(kid, "ru"), day=days_ru[di], t=t, proj=proj))
        lines_en.append(te[i].format(a=a_en, pl=pl[1], pl2=pl2[1], kid=nm(kid, "en"), day=days_en[di], t=t, proj=proj_en[proj]))
    return title_ru, "\n".join(lines_ru), title_en, "\n".join(lines_en)


out = open(sys.argv[3], "w", encoding="utf-8")
for n in range(N):
    kind = rng.choices(["fam", "team", "mail", "note"], weights=[35, 30, 20, 15])[0]
    d = date()
    if kind == "fam":
        who = rng.sample(family, 2)
        tr, te, ti_r, ti_e = FAMILY_RU, FAMILY_EN, f"Чат с {nm(who[0], 'ru')}", f"Chat with {nm(who[0], 'en')}"
        title_ru, text_ru, title_en, text_en = chat(who, tr, te, ti_r, ti_e)
        typ, lang = "chat", "ru"
    elif kind == "team":
        who = rng.sample(team, 3)
        title_ru, text_ru, title_en, text_en = chat(who, TEAM_RU, TEAM_EN, "Чат студии", "Studio chat")
        typ, lang = "chat", "ru"
    elif kind == "mail":
        c = rng.choice(clients)
        i = rng.randrange(len(MAIL_EN))
        di = rng.randrange(len(days_en))
        t = rng.choice(times)
        proj = rng.choice(projects)
        q = rng.randint(1, 4)
        title_en = MAIL_EN[i][0].format(proj=proj_en[proj], day=days_en[di])
        text_en = MAIL_EN[i][1].format(proj=proj_en[proj], day=days_en[di], t=t, c=nm(c, "en"), q=q)
        title_ru = MAIL_RU[i][0].format(proj=proj, day=days_ru[di])
        text_ru = MAIL_RU[i][1].format(proj=proj, day=days_ru[di], t=t, c=nm(c, "ru"), q=q)
        typ, lang = "email", "en"
    else:
        i = rng.randrange(len(NOTE_RU))
        it, idea, top, act = rng.choice(ITEMS), rng.choice(IDEAS), rng.choice(TOPICS), rng.choice(ACTS)
        who = rng.choice(family + team)
        kid = rng.choice(["sonya", "leva"])
        di = rng.randrange(len(days_ru))
        proj = rng.choice(projects)
        text_ru = NOTE_RU[i].format(items=it[0], who=nm(who, "ru"), day=days_ru[di], proj=proj, idea=idea[0], topic=top[0], kid=nm(kid, "ru"), act=act[0])
        text_en = NOTE_EN[i].format(items=it[1], who=nm(who, "en"), day=days_en[di], proj=proj_en[proj], idea=idea[1], topic=top[1], kid=nm(kid, "en"), act=act[1])
        title_ru, title_en, typ, lang = "Заметка", "Note", "note", "ru"
    out.write(json.dumps({"doc_id": f"f{n:06d}", "event": None, "type": typ, "date": d, "lang_orig": lang,
                          "title_ru": title_ru, "text_ru": text_ru, "title_en": title_en, "text_en": text_en},
                         ensure_ascii=False) + "\n")
