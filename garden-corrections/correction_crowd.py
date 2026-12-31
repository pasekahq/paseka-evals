"""The crowd of the world: about two thousand more claims per language, about sixty invented acquaintances and the owner's
small past, made from templates. Allergies, jobs, towns, insurances and hobbies of others lie close to what the cases
are about, so a candidate source has something to choose from. The same for every run."""

import random

SEED = 1384
PER_PERSON = 30
OWN = 200

FIRST = {
    "ru": ("Анна Борис Валентина Глеб Дарья Егор Жанна Захар Инна Кирилл Лариса Максим Наталья Павел Раиса Семён "
           "Татьяна Ульяна Фёдор Эдуард Юлия Яков Алла Богдан Виктор Галина Дмитрий Евгения Зоя Игорь").split(),
    "en": ("Alice Brian Carol Derek Emily Frank Grace Harry Irene Jack Kelly Leonard Molly Nigel Olivia Peter Rachel "
           "Simon Tracy Victor Wendy Zachary Audrey Bernard Chloe Douglas Edith Felix Gemma Howard").split()}
LAST = {
    "ru": ("Абрамович Бережко Вакуленко Гриценко Дорошенко Ермоленко Живаго Зинченко Ищенко Коваленко Лысенко "
           "Мороз Назаренко Остапенко Пархоменко Романенко Савченко Тимошенко Усик Франко Хоменко Цой Черных "
           "Шевчук Щербак Юрченко Ярош Бондаренко Величко Гнатюк").split(),
    "en": ("Archer Bishop Carter Dawson Ellison Fletcher Gardner Hughes Ingram Jennings Kendall Lawson Mercer "
           "Norris Osgood Palmer Quinn Ramsey Sutton Thornton Underwood Vaughan Walton Yates Barlow Chandler "
           "Draper Everett Fowler Goddard").split()}
WORDS = {
    "ru": {
        "job": ("бухгалтером электриком поваром юристом медсестрой водителем архитектором фармацевтом сварщиком "
                "переводчиком библиотекарем почтальоном").split(),
        "town": ("Калининграде Самаре Перми Казани Вологде Туле Твери Омске Сочи Рязани Мурманске Пскове").split(),
        "food": ("арахис клубнику рыбу мёд яйца кунжут шоколад киви креветки сельдерей цитрусовые горчицу").split(),
        "hobby": ("рыбалкой йогой плаванием шахматами танцами бегом пчеловодством вышивкой скалолазанием фотографией "
                  "теннисом гончарным_делом").split(),
        "pet": "собаку кошку попугая хомяка черепаху кролика".split(),
        "car": "Лада Шкода Рено Киа Фольксваген Тойота".split(),
        "language": "португальский английский испанский китайский турецкий польский".split(),
        "ill": "астма мигрень диабет гастрит артрит гипертония".split(),
        "thing": "лампу рюкзак чайник зонт стул плед термос будильник ножницы кастрюлю".split(),
        "month": "январе феврале марте апреле мае июне июле августе сентябре".split()},
    "en": {
        "job": ("an accountant,an electrician,a cook,a lawyer,a nurse,a driver,an architect,a pharmacist,a welder,"
                "a translator,a librarian,a postman").split(","),
        "town": "Cardiff Leeds Bristol York Exeter Dundee Norwich Oxford Derby Hull Swansea Perth".split(),
        "food": "peanuts strawberries fish honey eggs sesame chocolate kiwi shrimps celery citrus mustard".split(),
        "hobby": ("fishing,yoga,swimming,chess,dancing,running,beekeeping,embroidery,climbing,photography,tennis,"
                  "pottery").split(","),
        "pet": "dog cat parrot hamster tortoise rabbit".split(),
        "car": "Fiat Skoda Renault Kia Volkswagen Toyota".split(),
        "language": "Portuguese French Spanish Chinese Turkish Polish".split(),
        "ill": "asthma,migraine,diabetes,gastritis,arthritis,high blood pressure".split(","),
        "thing": "lamp backpack kettle umbrella chair blanket thermos clock vase saucepan".split(),
        "month": "January February March April May June July August September".split()}}
OF_PERSON = {
    "ru": ("{x} работает {job}.", "{x} живёт в {town}.", "{x} не ест {food}.", "{x} занимается {hobby} по выходным.",
           "{x} держит дома {pet}.", "{x} ездит на машине марки {car}.", "{x} учит {language} язык.",
           "У человека по имени {x} {ill}.", "{x} отмечает день рождения {day} числа.", "{x} снимает квартиру на {day} этаже.",
           "{x}: последний переезд в {year} году.", "{x} копит на отпуск в {town}.", "{x} предпочитает звонки до {hour} часов.",
           "{x} не любит {food2}.", "{x} продаёт {thing}.", "{x} платит страховку {day2} числа.",
           "{x} просит писать короткие письма, не длиннее {day} строк.", "{x} ходит в книжный клуб в {hour} часов.",
           "{x}: диплом университета {year2} года.", "{x} сдаёт кровь каждые {n} месяца.",
           "{x} водит детей в школу номер {day2}.", "{x} встречается с друзьями в {town2} раз в год.",
           "{x} хранит паспорт в сейфе номер {n}.", "{x} боится летать, последний полёт был в {year} году.",
           "{x} читает {n} книги в месяц.", "{x} носит обувь размера {size}.", "{x} встаёт в {early} утра.",
           "{x} держит у себя {thing2} семьи.", "{x} проходит обследование в {month}.",
           "{x} состоит в родительском комитете класса {n}."),
    "en": ("{x} works as {job}.", "{x} lives in {town}.", "{x} does not eat {food}.", "{x} goes {hobby} at weekends.",
           "{x} keeps a {pet} at home.", "{x} drives a {car}.", "{x} is learning {language}.", "{x} has {ill}.",
           "{x}'s birthday is on day {day} of the month.", "{x} rents a flat on floor {day}.", "{x} moved house in {year}.",
           "{x} is saving for a holiday in {town}.", "{x} prefers calls before {hour} o'clock.", "{x} dislikes {food2}.",
           "{x} is selling a {thing}.", "{x} pays the insurance on day {day2} of the month.",
           "{x} asks for short letters of at most {day} lines.", "{x} goes to a book club at {hour} o'clock.",
           "{x} left university in {year2}.", "{x} gives blood every {n} months.",
           "{x} takes the children to school number {day2}.", "{x} meets friends in {town2} once a year.",
           "{x} keeps a passport in safe number {n}.", "{x} is afraid of flying and last flew in {year}.",
           "{x} reads {n} books a month.", "{x} wears shoes of size {size}.", "{x} gets up at {early} in the morning.",
           "{x} borrowed a {thing2} from the family.", "{x} has a check-up in {month}.",
           "{x} is on the parents' committee of class {n}.")}
OF_OWNER = {
    "ru": ("{x} покупала {thing} в {month} {year} года.", "{x} была проездом в {town} в {year} году.",
           "{x} дарила знакомым {thing2} в {year2} году.", "{x} пробовала {food} в {town2} в {year} году."),
    "en": ("{x} bought a {thing} in {month} {year}.", "{x} passed through {town} in {year}.",
           "{x} gave friends a {thing2} in {year2}.", "{x} tried {food} in {town2} in {year}.")}


def values(rng: random.Random, words: dict) -> dict:
    out = {k: rng.choice(v).replace("_", " ") for k, v in words.items()}
    return out | {"food2": rng.choice(words["food"]), "town2": rng.choice(words["town"]), "thing2": rng.choice(words["thing"]),
                  "day": rng.randint(2, 28), "day2": rng.randint(2, 28), "hour": rng.randint(12, 20), "n": rng.randint(2, 4),
                  "year": rng.randint(2010, 2024), "year2": rng.randint(1995, 2009), "size": rng.randint(36, 45),
                  "early": rng.randint(5, 9)}


def crowd(lang: str, owner: str) -> list[dict]:
    """The claims, each with its card; no two with the same words."""
    rng, words = random.Random(f"{SEED}-{lang}"), WORDS[lang]
    first, last = FIRST[lang], LAST[lang]
    names = [f"{a} {b}" for shift in (0, 7) for a, b in zip(first, last[shift:] + last[:shift], strict=True)]
    out = [{"entity": n, "kind": "person", "text": t.format(x=n, **values(rng, words))} for n in names
           for t in OF_PERSON[lang][:PER_PERSON]]
    seen: dict[str, dict] = {}
    while len(seen) < OWN:
        text = rng.choice(OF_OWNER[lang]).format(x=owner, **values(rng, words))
        seen.setdefault(text, {"entity": "owner", "kind": "person", "text": text})
    return out + list(seen.values())
