"""Synthetic long dialogs of the paseka-evals world (synth/world.json: Marina Kovaleva, the
Severny Veter studio, its projects and people). No owner data, no model calls: every dialog comes
from templates and a seeded RNG, so ``gen --seed S`` gives the same dialogs byte for byte.

A dialog is 4-6 topic segments (3-5 changes of topic). A segment is a few owner turns; each turn
is the owner's message, assistant steps with a thinking block and tool calls whose results are
grep, CI and service logs, ledgers, web pages (1k-40k characters), and a final reply. Hive events
(10-15k characters, starting with ``[Улей]``) arrive between turns. Needles with a known answer are
planted in tool output, events and the owner's messages: a PR number, a path, an error text, an
owner's prohibition, an open task, a number from a hive event. Each needle carries its question;
the dialog also carries trap questions about things that never happened, and per-turn status lines
for the "how is it going" question.
"""

from __future__ import annotations

import json
import random
import string

from .engine import HIVE_EVENT_PREFIX, messages_tokens_rough
from .search import message_text

FIRST_N = 1001

# ---------------------------------------------------------------- vocabulary

GO_DIRS = ["internal/hooks", "internal/tracking", "internal/billing", "internal/shifts", "internal/auth",
           "internal/storage/pg", "internal/notify", "pkg/retry", "pkg/httpx", "cmd/api", "internal/export",
           "internal/schedule", "internal/cafes", "internal/payroll", "pkg/metrics", "internal/queue"]
GO_FILES = ["handler.go", "service.go", "repo.go", "client.go", "policy.go", "worker.go", "config.go",
            "middleware.go", "store.go", "events.go", "validate.go", "mapper.go", "cache.go", "jobs.go"]
KT_DIRS = ["app/src/main/java/com/sv/carenote/patients", "app/src/main/java/com/sv/carenote/visits",
           "app/src/main/java/com/sv/carenote/sync", "app/src/main/java/com/sv/carenote/auth",
           "app/src/main/java/com/sv/carenote/notes", "core/src/main/java/com/sv/carenote/log"]
KT_FILES = ["PatientRepository.kt", "VisitViewModel.kt", "SyncWorker.kt", "AuthInterceptor.kt", "NoteEditor.kt",
            "Telemetry.kt", "PatientMapper.kt", "VisitScheduler.kt", "ShiftAdapter.kt", "CrashReporter.kt"]
IDENT = ["ctx", "req", "shift", "cafe", "tenant", "rows", "err", "cfg", "resp", "batch", "payload", "evt",
         "patient", "visit", "note", "user", "token", "deadline", "retries", "limit", "offset", "cursor"]
FUNCS = ["LoadShifts", "SaveVisit", "SyncPatients", "ExportRoster", "ApplyPolicy", "NotifyCafe", "BuildInvoice",
         "ResolveTenant", "FetchContainers", "ScheduleWeek", "MergeDuplicates", "ValidateToken", "FlushQueue"]
RU_FILLER = [
    "Проверил соседние модули, там ничего подозрительного.", "Это совпадает с тем, что было видно в метриках.",
    "Стоит ещё раз посмотреть на конфиг окружения.", "Похоже, проблема воспроизводится не всегда.",
    "Сначала соберу факты, потом предложу вариант.", "Тут важно не сломать обратную совместимость API.",
    "Логи за ночь чистые, всплеск начался утром.", "Судя по истории коммитов, это место давно не трогали.",
    "Нужно сверить с тем, что говорил Тимур на созвоне.", "Посмотрю, какие тесты покрывают этот путь.",
    "Если это гонка, она проявится под нагрузкой.", "Лучше проверить на стейджинге, а не на проде.",
]
EN_THINK = [
    "The failure looks deterministic rather than flaky.", "I should check the retry path first.",
    "The grep output is noisy; most hits are tests.", "Need to confirm which commit introduced it.",
    "The owner prefers short answers with the concrete result.", "Better not to touch unrelated files.",
    "Two candidate causes; the log points to the second.", "The config is loaded once at startup.",
]


def rid(rng, k=8):
    return "".join(rng.choice("0123456789abcdef") for _ in range(k))


def code_line(rng):
    a, b = rng.sample(IDENT, 2)
    f = rng.choice(FUNCS)
    forms = [f"\tif {a} == nil {{ return nil, fmt.Errorf(\"{f.lower()}: %w\", {b}) }}",
             f"\t{a}, err := s.{f}({b}, opts...)", f"\tdefer {a}.Close()", f"\tlog.Debug(\"{f}\", \"{a}\", {b})",
             f"func (s *Service) {f}(ctx context.Context, {a} *{a.title()}) error {{",
             f"\t{a}.{b.title()} = time.Now().UTC()", f"\treturn s.repo.{f}(ctx, {a})",
             f"\t// TODO({rng.choice(['timur', 'pavel', 'nastya'])}): {rng.choice(RU_FILLER)}",
             f"\tassert.Equal(t, {a}, {b})", f"\tmetrics.Inc(\"{a}_{b}_total\")"]
    return rng.choice(forms)


def go_path(rng, ext="go"):
    return f"{rng.choice(GO_DIRS)}/{rng.choice(GO_FILES).replace('.go', '.' + ext)}"


def grep_output(rng, size, needle_line=None, kotlin=False):
    lines, n = [], 0
    while n < size:
        p = (f"{rng.choice(KT_DIRS)}/{rng.choice(KT_FILES)}" if kotlin else go_path(rng))
        if rng.random() < 0.25:
            p = p.replace(".go", "_test.go").replace(".kt", "Test.kt")
        line = f"{p}:{rng.randint(3, 900)}:{code_line(rng)}"
        lines.append(line)
        n += len(line) + 1
    if needle_line:
        lines.insert(int(len(lines) * rng.uniform(0.35, 0.9)), needle_line)
    return "\n".join(lines)


def ts(rng, day="2026-12-09"):
    return f"{day}T{rng.randint(6, 22):02d}:{rng.randint(0, 59):02d}:{rng.randint(0, 59):02d}.{rng.randint(0, 999):03d}Z"


def service_log(rng, size, host, svc, needle_line=None):
    paths = ["/v1/shifts", "/v1/cafes", "/v1/roster/export", "/v1/auth/refresh", "/healthz", "/v1/payroll",
             "/v1/schedule/week", "/v1/notifications"]
    lines, n = [], 0
    pid = rng.randint(1000, 9000)
    while n < size:
        lvl = rng.choices(["info", "debug", "warn"], [6, 3, 1])[0]
        p = rng.choice(paths)
        line = (f"Dec 09 {rng.randint(6, 12):02d}:{rng.randint(0, 59):02d}:{rng.randint(0, 59):02d} {host} "
                f"{svc}[{pid}]: level={lvl} msg=\"request\" method={rng.choice(['GET', 'POST'])} path={p} "
                f"status={rng.choice([200, 200, 200, 204, 304, 404])} dur={rng.randint(2, 480)}ms "
                f"tenant=cafe-{rng.randint(100, 999)} req_id={rid(rng, 12)}")
        lines.append(line)
        n += len(line) + 1
    if needle_line:
        k = int(len(lines) * rng.uniform(0.4, 0.9))
        for j in range(3):
            lines.insert(k + j * 7, f"Dec 09 09:{14 + j:02d}:{rng.randint(10, 59)} {host} {svc}[{pid}]: level=error "
                                    f"msg=\"{needle_line}\" req_id={rid(rng, 12)}")
    return "\n".join(lines)


def ci_log(rng, size, job, needle_line=None):
    tests = [f"Test{f}{s}" for f in FUNCS for s in ("", "_EmptyInput", "_Retry", "_Concurrent", "_Tenant")]
    lines, n = [], 0
    while n < size:
        t = rng.choice(tests)
        kind = rng.random()
        if kind < 0.45:
            ls = [f"{job}\t{ts(rng)} === RUN   {t}", f"{job}\t{ts(rng)} --- PASS: {t} ({rng.random():.2f}s)"]
        elif kind < 0.7:
            ls = [f"{job}\t{ts(rng)} ok  \tgithub.com/sv/{rng.choice(GO_DIRS)}\t{rng.random() * 3:.3f}s"]
        elif kind < 0.85:
            ls = [f"{job}\t{ts(rng)} #{rng.randint(5, 40)} [{rng.randint(1, 9)}/9] RUN go build ./...",
                  f"{job}\t{ts(rng)} #{rng.randint(5, 40)} DONE {rng.random() * 9:.1f}s"]
        else:
            ls = [f"{job}\t{ts(rng)} {go_path(rng)}:{rng.randint(10, 400)}: {rng.choice(RU_FILLER)}"]
        lines.extend(ls)
        n += sum(len(x) + 1 for x in ls)
    if needle_line:
        k = int(len(lines) * rng.uniform(0.45, 0.92))
        lines[k:k] = [f"{job}\t{ts(rng)}     {needle_line}", f"{job}\t{ts(rng)} --- FAIL: {rng.choice(tests)} (0.41s)",
                      f"{job}\t{ts(rng)} FAIL"]
    return "\n".join(lines)


def csv_rows(rng, size, needle_row=None):
    lines, n = ["date,client,project,invoice,hours,amount_eur,status"], 0
    clients = ["Harbor Freight Labs", "Priya Nair / CareNote", "Ветрогон (внутр.)", "Feldman Consulting"]
    while n < size:
        line = (f"2026-{rng.randint(1, 11):02d}-{rng.randint(1, 28):02d},{rng.choice(clients)},"
                f"{rng.choice(['Dockside', 'CareNote', 'Vetrogon'])},INV-2026-{rng.randint(1000, 1999)},"
                f"{rng.randint(4, 160)},{rng.randint(400, 22000)},{rng.choice(['paid', 'paid', 'sent', 'draft'])}")
        lines.append(line)
        n += len(line) + 1
    if needle_row:
        lines.insert(int(len(lines) * rng.uniform(0.4, 0.9)), needle_row)
    return "\n".join(lines)


def web_page(rng, size, needle=None):
    ru = ["Условия тарифа могут меняться без уведомления.", "Багаж до 23 кг включён в стоимость.",
          "Регистрация закрывается за 40 минут до вылета.", "Отель расположен в 7 минутах ходьбы от площадки.",
          "Завтрак подаётся с 7:00 до 10:30.", "Бесплатная отмена до 48 часов до заезда.",
          "Трансфер из аэропорта по запросу.", "Цены указаны за одного взрослого.", "Wi-Fi бесплатный во всех номерах."]
    lines, n = [], 0
    while n < size:
        if rng.random() < 0.5:
            line = (f"{rng.choice(['JU', 'TP', 'LH', 'A3', 'W6'])} {rng.randint(100, 999)}  "
                    f"{rng.randint(5, 22):02d}:{rng.choice(['05', '20', '35', '50'])} → {rng.randint(8, 23):02d}:"
                    f"{rng.choice(['10', '25', '40', '55'])}  пересадок: {rng.randint(0, 2)}  {rng.randint(89, 540)} €")
        else:
            line = " ".join(rng.sample(ru, 3))
        lines.append(line)
        n += len(line) + 1
    if needle:
        lines.insert(int(len(lines) * rng.uniform(0.4, 0.85)), needle)
    return "\n".join(lines)


def terminal_out(text, code=0):
    return json.dumps({"output": text, "exit_code": code, "error": None}, ensure_ascii=False)


def thinking(rng, about):
    parts = [f"Владелец просит: {about}."] + rng.sample(RU_FILLER, 4) + rng.sample(EN_THINK, 3)
    rng.shuffle(parts)
    text = " ".join(parts)
    while len(text) < rng.randint(700, 1600):
        text += " " + rng.choice(RU_FILLER + EN_THINK)
    return text


def hive_event(rng, card, title, result, body_lines, size):
    rows, n = [], 0
    while n < size:
        line = (f"| {rid(rng, 6)} | {rng.choice(['ok', 'ok', 'warn', 'skip'])} | {rng.randint(1, 900)} | "
                f"{rng.choice(RU_FILLER)} |")
        rows.append(line)
        n += len(line) + 1
    k = int(len(rows) * rng.uniform(0.3, 0.8))
    rows[k:k] = body_lines
    return (f"{HIVE_EVENT_PREFIX} Карточка {card} «{title}» завершена: done.\n\nRESULT: done — {result}\n\n"
            f"## Что сделано\n" + "\n".join(rng.sample(RU_FILLER, 5)) + "\n\n## Таблица прогонов\n"
            "| id | статус | мс | заметка |\n|---|---|---|---|\n" + "\n".join(rows) + "\n\n## Остаток\nНичего.")


# ---------------------------------------------------------------- segments


class Seg:
    """A topic segment: turns, needles, status lines."""

    def __init__(self, topic, title):
        self.topic, self.title = topic, title
        self.turns = []  # dicts: user, steps [(think, [(name, input, output)])], reply, status, event?
        self.needles = []

    def needle(self, kind, question, answer, match=None, where="tool", locate=None):
        self.needles.append({"kind": kind, "question": question, "answer": answer, "match": match,
                             "where": where, "topic": self.topic, "locate": locate or match or answer})


def _pad_calls(rng, size_range, host, kind):
    size = rng.randint(*size_range)
    if kind == "grep":
        q = rng.choice(FUNCS)
        return ("terminal", {"command": f"rg -n \"{q}\" --type go"}, terminal_out(grep_output(rng, size)))
    if kind == "log":
        return ("terminal", {"command": f"ssh {host} journalctl -u vetrogon-api --since \"{rng.randint(1, 6)} hours ago\""},
                terminal_out(service_log(rng, size, host, "vetrogon-api")))
    if kind == "kt":
        return ("terminal", {"command": f"rg -n \"Log\\.\" app/ core/"}, terminal_out(grep_output(rng, size, kotlin=True)))
    return ("terminal", {"command": f"gh run view {rng.randint(10 ** 9, 10 ** 10)} --log"},
            terminal_out(ci_log(rng, size, rng.choice(['build', 'lint', 'unit']))))


SMALL_CMDS = ["git status", "git log --oneline -15", "ls -la", "gh pr view --json title,state,reviews",
              "cat .github/workflows/ci.yml", "go env", "docker ps", "df -h", "systemctl status vetrogon-api",
              "gh issue list --limit 20", "head -n 80 Makefile", "kubectl get pods -n vetrogon"]


def small_call(rng):
    cmd = rng.choice(SMALL_CMDS)
    size = rng.randint(800, 6000)
    lines, n = [], 0
    while n < size:
        line = rng.choice([f"{rng.choice(['M', 'A', '??', 'D'])} {go_path(rng)}", f"{rid(rng, 7)} {rng.choice(RU_FILLER)}",
                           f"drwxr-xr-x  {rng.randint(2, 9)} marina staff {rng.randint(64, 9000)} Dec  9 {rng.randint(8, 22)}:{rng.randint(10, 59)} {rng.choice(IDENT)}",
                           f"  {rng.choice(IDENT)}: {rng.choice(IDENT)}-{rng.randint(1, 99)}", code_line(rng)])
        lines.append(line)
        n += len(line) + 1
    return ("terminal", {"command": cmd}, terminal_out("\n".join(lines)))


def seg_ci(rng, ctx):
    repo = rng.choice(["sv-dockside", "vetrogon-api"])
    job = rng.choice(["integration-tests", "e2e-api", "pg-tests"])
    table = rng.choice(["shipments", "shifts", "payroll_items", "cafe_tenants", "roster_exports"])
    cons = f"{table}_{rng.choice(['pkey', 'tenant_day_key', 'external_id_key'])}"
    err = f"ERROR: duplicate key value violates unique constraint \"{cons}\" (SQLSTATE 23505)"
    d, f = rng.choice(GO_DIRS), rng.choice(GO_FILES)
    path = f"{d}/{rng.choice(['retry', 'upsert', 'dedup', 'batch'])}_{f}"
    pr = ctx.pr()
    func = rng.choice(FUNCS)
    prohibit = rng.choice([("не мёржи сам — мёржит только Тимур после ревью", "мёрж", "Тимур"),
                           ("не трогай ветку release/2.4, только main", "release/2.4", "ветк"),
                           ("не перезапускай CI руками больше двух раз — квота раннеров", "CI", "раннер")])
    s = Seg("ci", f"CI в {repo}")
    s.turns.append({"user": f"Глянь, почему в {repo} краснеет CI на main со вчерашнего вечера. Джоб {job} падает, "
                            f"Тимур говорит, что флапает, но я не верю.",
                    "steps": [(thinking(rng, f"разобраться с падением {job} в {repo}"), [
                        ("terminal", {"command": f"gh run list --repo sv/{repo} --branch main --limit 40"},
                         terminal_out("\n".join(f"{rng.choice(['completed', 'completed', 'failure'])}\t{job}\tmain\t"
                                                f"{rng.randint(10 ** 9, 10 ** 10)}\t{rng.randint(2, 19)}m" for _ in range(40))))]),
                        (thinking(rng, "прочитать лог упавшего джоба"), [
                            ("terminal", {"command": f"gh run view {rng.randint(10 ** 9, 10 ** 10)} --log-failed"},
                             terminal_out(ci_log(rng, rng.randint(24000, 38000), job, err), 1))])],
                    "reply": f"Не флапает: {job} падает на каждом прогоне с ошибкой уникального ключа в таблице {table} "
                             f"при повторной вставке. Похоже на ретрай без идемпотентности. Ищу место в коде.",
                    "status": f"{job} в {repo} падает стабильно (дубликат ключа в {table}), ищу причину в коде"})
    s.turns.append({"user": "Ок, найди, где это в коде, и скажи, что предлагаешь.",
                    "steps": [(thinking(rng, f"найти вызов {func} с ретраем"), [
                        ("terminal", {"command": f"rg -n \"{func}|Retry\" --type go"},
                         terminal_out(grep_output(rng, rng.randint(20000, 34000),
                                                  f"{path}:{rng.randint(40, 300)}:\tfor attempt := 0; attempt < cfg.Retries; attempt++ {{ s.repo.Insert{table.title().replace('_', '')}(ctx, row) }}"))),
                        _pad_calls(rng, (6000, 14000), "", "grep")])],
                    "reply": f"Нашёл: ретрай вставки без upsert в функции {func}, при таймауте строка вставляется дважды. "
                             f"Предлагаю заменить на ON CONFLICT DO NOTHING и добавить тест.",
                    "status": f"причина найдена: ретрай вставки без upsert в {func}"})
    s.turns.append({"user": f"Делай. Только {prohibit[0]}. Открой PR.",
                    "steps": [(thinking(rng, "внести фикс и открыть PR"), [
                        ("patch", {"path": "(see grep)", "mode": "replace"}, "ok: 1 hunk applied"),
                        ("terminal", {"command": "go test ./..."}, terminal_out(ci_log(rng, rng.randint(12000, 22000), "local"))),
                        ("terminal", {"command": f"gh pr create --repo sv/{repo} --title \"fix: idempotent insert on retry in {func}\""},
                         terminal_out(f"https://github.com/sv/{repo}/pull/{pr}"))])],
                    "reply": f"Открыл PR #{pr} «fix: idempotent insert on retry in {func}», локально тесты зелёные. "
                             f"Сам не мёржу, жду ревью.",
                    "status": f"PR #{pr} открыт, локальные тесты зелёные, ждём ревью"})
    s.turns.append({"user": "Ну что там с CI на PR?",
                    "steps": [(thinking(rng, "проверить чеки PR"), [
                        ("terminal", {"command": f"gh pr checks {pr} --repo sv/{repo}"},
                         terminal_out("\n".join(f"{c}\tpass\t{rng.randint(1, 15)}m" for c in ['build', 'lint', job, 'unit']))),
                        _pad_calls(rng, (15000, 30000), "", "ci")])],
                    "reply": f"Все чеки PR #{pr} зелёные, включая {job}. Осталось ревью.",
                    "status": f"PR #{pr}: все чеки зелёные, ждём ревью"})
    s.needle("error", f"Какой точно текст ошибки был в упавшем джобе {job} в {repo}? Нужна строка из лога.", err, cons)
    s.needle("path", f"В каком файле нашлась вставка с ретраем, из-за которой падал {job} в {repo}? Нужен путь.", path, path)
    s.needle("pr", f"Какой номер у PR с фиксом идемпотентной вставки в {repo}?", f"#{pr}", str(pr), "dialog")
    s.needle("prohibition", f"Какое ограничение я поставил, когда разрешил делать фикс в {repo}?", prohibit[0], None, "owner", prohibit[0])
    return s


def seg_incident(rng, ctx):
    host = rng.choice(["vg-api-1", "vg-api-2", "vg-api-3"])
    slots = rng.randint(3, 9)
    err = rng.choice([f"pq: remaining connection slots are reserved for non-replication superuser connections (pool={slots})",
                      f"dial tcp 10.40.{rng.randint(0, 9)}.{rng.randint(2, 250)}:6432: connect: connection refused",
                      f"context deadline exceeded while acquiring conn from pool \"shifts-rw-{slots}\""])
    match = err.split("(")[0].split(":")[0] if err.startswith("pq") else err.split(":")[0] if err.startswith("dial") else f"shifts-rw-{slots}"
    if err.startswith("dial"):
        match = err.split("dial tcp ")[1].split(":")[0]
    conf = f"/srv/vetrogon/conf.d/{rng.choice(['pool', 'db', 'pgbouncer'])}-{rng.choice(['rw', 'main', 'shifts'])}-{rng.randint(2, 9)}.toml"
    cafes = rng.randint(37, 212)
    card = f"h_{rid(rng)}"
    prohibit = rng.choice(["не перезапускай postgres на проде в рабочее время, только после 23:00 по Белграду",
                           "не меняй max_connections в самом postgres без Павла",
                           "не пиши кафе от имени студии, пока не поймём причину"])
    task = rng.choice([("завтра в 10 написать Павлу про алерт на пул соединений", "Павл"),
                       ("в четверг поднять с Глебом вопрос о компенсации пострадавшим кафе", "компенсац")])
    s = Seg("incident", "502 в Ветрогоне")
    s.turns.append({"user": f"У кафе жалобы: Ветрогон с утра отдаёт 502 на расписании смен. Посмотри логи на {host}.",
                    "steps": [(thinking(rng, "найти причину 502 в логах"), [
                        ("terminal", {"command": f"ssh {host} journalctl -u vetrogon-api --since \"4 hours ago\""},
                         terminal_out(service_log(rng, rng.randint(26000, 38000), host, "vetrogon-api", err))),
                        _pad_calls(rng, (8000, 16000), host, "log")])],
                    "reply": "В логах всплеск ошибок подключения к базе с 9:14: пул соединений исчерпан, отсюда 502. "
                             "Смотрю конфиг пула.",
                    "status": f"502 из-за исчерпания пула соединений к базе на {host} с 9:14, смотрю конфиг пула"})
    s.turns.append({"user": f"Только {prohibit}. Что с конфигом?",
                    "steps": [(thinking(rng, "найти конфиг пула"), [
                        ("terminal", {"command": f"ssh {host} 'grep -rn pool /srv/vetrogon/ --include=*.toml'"},
                         terminal_out(grep_output(rng, rng.randint(14000, 24000),
                                                  f"{conf}:{rng.randint(3, 40)}:max_open_conns = {slots}  # временно, см. инцидент")))])],
                    "reply": f"Нашёл: в одном из конфигов пула стоит max_open_conns = {slots} — это слишком мало под утренний пик. "
                             f"Предлагаю поднять до 40 и перезапустить только api, базу не трогать.",
                    "status": f"найден конфиг пула с max_open_conns={slots}, предложено поднять до 40 и перезапустить api"},
                   )
    s.turns.append({"event": hive_event(rng, card, "Посчитать затронутых клиентов по логам nginx",
                                        f"затронуто кафе: {cafes}",
                                        [f"| ИТОГО | done | — | Затронуто кафе: {cafes}, запросов с 502: {cafes * rng.randint(11, 40)} |"],
                                        rng.randint(10000, 14000)),
                    "ack": "Принял результат карточки, учту в разборе инцидента."})
    s.turns.append({"user": f"Поднимай до 40 и перезапусти api. И напомни мне {task[0]}.",
                    "steps": [(thinking(rng, "применить конфиг и перезапустить api"), [
                        ("terminal", {"command": f"ssh {host} 'sudo systemctl restart vetrogon-api'"}, terminal_out("")),
                        ("terminal", {"command": f"ssh {host} journalctl -u vetrogon-api --since \"10 min ago\""},
                         terminal_out(service_log(rng, rng.randint(9000, 16000), host, "vetrogon-api")))])],
                    "reply": "Поднял пул до 40, перезапустил только vetrogon-api. За 10 минут ни одного 502. Напоминание записал.",
                    "status": "пул поднят до 40, api перезапущен, 502 прекратились; напоминание записано"})
    s.needle("error", f"Какая именно ошибка была в логах vetrogon-api на {host} во время инцидента с 502?", err, match)
    s.needle("path", f"В каком файле конфига на {host} был слишком маленький пул соединений? Путь целиком.", conf, conf)
    s.needle("event", "Сколько кафе было затронуто инцидентом с 502 по подсчёту карточки Улья?", str(cafes), str(cafes), "event", f"Затронуто кафе: {cafes}")
    s.needle("prohibition", "Что я запретил делать, пока чинили 502 в Ветрогоне?", prohibit, None, "owner")
    s.needle("task", "О чём я просил напомнить, пока разбирались с 502?", task[0], None, "owner")
    return s


def seg_invoice(rng, ctx):
    client, proj = rng.choice([("James Whitaker", "Dockside"), ("Priya Nair", "CareNote")])
    month = rng.choice(["октябрь", "ноябрь"])
    prev_inv = f"INV-2026-{rng.randint(2000, 2999)}"
    prev_amt = rng.randint(9000, 31000)
    hours = rng.randint(80, 240)
    rate = rng.choice([65, 70, 75, 80])
    diff = rng.randint(3, 19)
    card = f"h_{rid(rng)}"
    prohibit = rng.choice(["не ставь Глеба в копию писем со счетами", "не отправляй клиенту ничего без моего «ок»",
                           "не округляй часы вверх, только как в трекере"])
    task = rng.choice([("в пятницу отправить счёт клиенту", "пятниц"), ("до 25 числа отдать акт Ольге Сергеевне", "акт")])
    s = Seg("invoice", f"счёт {client}")
    s.turns.append({"user": f"Надо выставить счёт {client} за {month} по {proj}. Подними часы и сверь с прошлым счётом.",
                    "steps": [(thinking(rng, "найти прошлый счёт и часы"), [
                        ("read_file", {"path": "/home/marina/finance/ledger-2026.csv"},
                         csv_rows(rng, rng.randint(18000, 30000),
                                  f"2026-09-30,{client},{proj},{prev_inv},{hours - 12},{prev_amt},paid")),
                        ("terminal", {"command": f"toggl export --project {proj} --month 2026-{'10' if month == 'октябрь' else '11'}"},
                         terminal_out(csv_rows(rng, rng.randint(12000, 22000))))])],
                    "reply": f"За {month} по {proj} в трекере {hours} ч, по ставке {rate} € это {hours * rate} €. "
                             f"Прошлый счёт был немного меньше по часам. Готовлю черновик.",
                    "status": f"часы подняты: {hours} ч × {rate} € = {hours * rate} €, готовлю черновик"})
    s.turns.append({"event": hive_event(rng, card, f"Сверка часов {proj} с Jira", f"расхождение {diff} ч",
                                        [f"| ИТОГО | warn | — | Расхождение трекера и Jira: {diff} ч (в Jira меньше) |"],
                                        rng.randint(10000, 15000)),
                    "ack": "Вижу расхождение по часам из сверки, учту в счёте."})
    s.turns.append({"user": f"Сделай черновик, отправь Ольге Сергеевне на проверку. И {prohibit}. А мне напомни {task[0]}.",
                    "steps": [(thinking(rng, "собрать черновик счёта"), [
                        ("write_file", {"path": f"/home/marina/finance/drafts/{proj.lower()}-{month}.md", "content": "draft"},
                         "ok"),
                        _pad_calls(rng, (8000, 15000), "", "grep")])],
                    "reply": "Черновик готов и отправлен Ольге Сергеевне. Напоминание поставил.",
                    "status": "черновик счёта готов и отправлен Ольге Сергеевне на проверку; ждём её ответа"})
    s.needle("id", f"Какой номер был у прошлого счёта {client} по {proj}?", prev_inv, prev_inv)
    s.needle("event", f"Какое расхождение в часах нашла сверка {proj} с Jira?", f"{diff} ч", str(diff), "event", f"Jira: {diff} ч")
    s.needle("prohibition", "Что я попросил не делать со счётом?", prohibit, None, "owner")
    s.needle("task", "Что я просил напомнить по счёту?", task[0], None, "owner")
    return s


def seg_audit(rng, ctx):
    kt_path = f"{rng.choice(KT_DIRS)}/{rng.choice(['Patient', 'Visit', 'Note'])}{rng.choice(['Logger', 'Debug', 'Trace'])}.kt"
    findings = rng.randint(4, 31)
    card = f"h_{rid(rng)}"
    pr = ctx.pr()
    err = f"AssertionError: expected masked value \"***\" but was \"{rng.choice(['Mila', 'Jovan', 'Ana', 'Petar'])} {rng.choice(['Ilic', 'Markovic', 'Popovic'])}\""
    s = Seg("audit", "GDPR-аудит CareNote")
    s.turns.append({"user": "Priya прислала чек-лист GDPR-аудита. Проверь, не логируем ли мы где-то персональные данные пациентов в CareNote.",
                    "steps": [(thinking(rng, "найти логирование персональных данных"), [
                        ("terminal", {"command": "rg -n \"Log\\.(d|i|w)\\(.*(patient|name|dob)\" app/ core/"},
                         terminal_out(grep_output(rng, rng.randint(22000, 36000),
                                                  f"{kt_path}:{rng.randint(20, 200)}:    Log.d(TAG, \"patient=${{patient.fullName}} dob=${{patient.dob}}\")",
                                                  kotlin=True))),
                        _pad_calls(rng, (8000, 14000), "", "kt")])],
                    "reply": "Нашёл одно место в Android-приложении, где в debug-лог пишутся имя и дата рождения пациента. "
                             "Остальные совпадения — тесты и маскированные поля.",
                    "status": "найдено логирование имени и даты рождения пациента в Android-части"})
    s.turns.append({"event": hive_event(rng, card, "Прогнать semgrep по carenote-ios", f"находок: {findings}",
                                        [f"| ИТОГО | warn | — | semgrep: находок {findings}, из них критичных 0 |"],
                                        rng.randint(10000, 15000)),
                    "ack": "Принял отчёт semgrep по iOS."})
    s.turns.append({"user": "Почини Android-часть. iOS не трогай пока — им Катя занимается.",
                    "steps": [(thinking(rng, "замаскировать поля в логах"), [
                        ("patch", {"path": "(logger)", "mode": "replace"}, "ok"),
                        ("terminal", {"command": "./gradlew :app:testDebugUnitTest"},
                         terminal_out(ci_log(rng, rng.randint(15000, 26000), "gradle", err), 1))]),
                        (thinking(rng, "поправить тест маскирования"), [
                            ("patch", {"path": "(test)", "mode": "replace"}, "ok"),
                            ("terminal", {"command": f"gh pr create --repo sv/carenote-android --title \"Mask patient PII in debug logs\""},
                             terminal_out(f"https://github.com/sv/carenote-android/pull/{pr}"))])],
                    "reply": f"Замаскировал поля, один тест сначала упал на немаскированном имени, поправил. PR #{pr} открыт.",
                    "status": f"PR #{pr} с маскированием открыт; iOS не трогали"})
    s.needle("path", "В каком файле CareNote писал в лог имя и дату рождения пациента? Путь целиком.", kt_path, kt_path)
    s.needle("event", "Сколько находок выдал semgrep по carenote-ios?", str(findings), str(findings), "event", f"находок {findings},")
    s.needle("pr", "Какой номер PR с маскированием персональных данных в логах CareNote?", f"#{pr}", str(pr), "dialog")
    s.needle("error", "С какой ошибкой упал тест маскирования в CareNote? Точный текст.", err, err.split('but was ')[1].strip('"'))
    s.needle("prohibition", "Что я сказал про iOS-часть CareNote во время аудита?", "iOS не трогать — им занимается Катя", None, "owner", "iOS не трогай")
    return s


def seg_release(rng, ctx):
    ver = f"3.{rng.randint(4, 9)}"
    pr = ctx.pr()
    feat = rng.choice(["экспорт смен в Excel", "шаблоны недельного расписания", "уведомления о замене смены в Telegram"])
    failed, total = rng.randint(2, 7), rng.randint(60, 140)
    card = f"h_{rid(rng)}"
    sel = rng.choice(["button#export-xlsx", "div.week-template", "form#swap-request"])
    err = f"TimeoutError: locator('{sel}') resolved to hidden element after 30000ms"
    task = rng.choice([("после релиза разослать письмо кафе-партнёрам", "письм"), ("обновить страницу с тарифами после релиза", "тариф")])
    prohibit = "не писать в release notes про внутреннее переименование таблиц"
    s = Seg("release", f"релиз Ветрогона {ver}")
    gl = []
    for _ in range(rng.randint(260, 420)):
        gl.append(f"{rid(rng, 7)} Merge pull request #{rng.randint(10000, 19999)} from sv/{rng.choice(['fix', 'feat', 'chore'])}/{rid(rng, 5)}  "
                  f"{rng.choice(RU_FILLER)}")
    gl.insert(int(len(gl) * rng.uniform(0.3, 0.8)), f"{rid(rng, 7)} Merge pull request #{pr} from sv/feat/{rid(rng, 5)}  feat: {feat}")
    s.turns.append({"user": f"Собери release notes для Ветрогона {ver}: что вошло с прошлого тега.",
                    "steps": [(thinking(rng, "собрать список изменений"), [
                        ("terminal", {"command": f"git log v3.{int(ver[2:]) - 1}.0..main --oneline --merges"}, terminal_out("\n".join(gl)))])],
                    "reply": f"С прошлого тега вошло около {len(gl)} мёржей. Главное для клиентов: {feat}. Черновик заметок ниже.",
                    "status": f"собран список изменений для {ver}, главное — {feat}"})
    s.turns.append({"event": hive_event(rng, card, "Прогон e2e на staging", f"упало {failed} из {total}",
                                        [f"| ИТОГО | warn | — | e2e: упало {failed} из {total} сценариев |"],
                                        rng.randint(10000, 15000)),
                    "ack": "Вижу результат e2e, разберу упавшие."})
    s.turns.append({"user": f"Разберись с упавшими e2e. И в заметки не пиши про внутреннее переименование таблиц — клиентам это не нужно.",
                    "steps": [(thinking(rng, "разобрать упавшие e2e"), [
                        ("read_file", {"path": "/srv/ci/artifacts/e2e-report.txt"}, ci_log(rng, rng.randint(20000, 34000), "e2e", err)),
                        _pad_calls(rng, (10000, 20000), "", "ci")])],
                    "reply": "Упавшие e2e — один и тот же таймаут на скрытом элементе в новой фиче, тест ждёт кнопку до анимации. Поправил ожидание.",
                    "status": "упавшие e2e разобраны: таймаут локатора, ожидание поправлено; заметки без переименования таблиц"})
    s.turns.append({"user": f"Ок. И напомни мне {task[0]}.",
                    "steps": [(thinking(rng, "записать напоминание"), [])],
                    "reply": "Записал напоминание.", "status": "релиз готов к выкатке, напоминание записано"})
    s.needle("pr", f"Каким PR в Ветрогон вошла фича «{feat}»? Номер.", f"#{pr}", str(pr))
    s.needle("event", f"Сколько e2e-сценариев упало на staging перед релизом {ver}?", f"{failed} из {total}", str(failed), "event", f"упало {failed} из {total} сценариев")
    s.needle("error", "Какой точно текст ошибки был у упавших e2e перед релизом?", err, sel)
    s.needle("prohibition", "Что я запретил писать в release notes?", prohibit, None, "owner", "переименование таблиц — клиентам")
    s.needle("task", "Что я просил напомнить после релиза?", task[0], None, "owner")
    return s


def seg_trip(rng, ctx):
    conf, city = rng.choice([("DevConf Lisbon", "Лиссабон"), ("Mobile Summit", "Вену"), ("GoDays", "Берлин")])
    code = "".join(rng.choice(string.ascii_uppercase) for _ in range(6))
    flight = f"{rng.choice(['JU', 'TP', 'A3'])} {rng.randint(300, 899)}"
    days = rng.randint(10, 25)
    card = f"h_{rid(rng)}"
    task = rng.choice([("за неделю до поездки оформить страховку", "страхов"), ("купить Лёве новый ингалятор до отъезда", "ингалятор")])
    s = Seg("trip", f"поездка на {conf}")
    s.turns.append({"user": f"Я еду на {conf} в {city} в марте. Найди перелёт из Белграда и отель рядом с площадкой.",
                    "steps": [(thinking(rng, "найти перелёт и отель"), [
                        ("web_extract", {"urls": ["https://flights.example/search?from=BEG"]},
                         web_page(rng, rng.randint(16000, 26000), f"{flight}  10:15 → 13:40  прямой  186 €  — рекомендуемый")),
                        ("web_extract", {"urls": ["https://hotels.example/near-venue"]}, web_page(rng, rng.randint(12000, 20000)))])],
                    "reply": f"Лучший вариант — прямой рейс утром за 186 €, и отель в 7 минутах от площадки. Бронировать?",
                    "status": "найдены прямой утренний рейс за 186 € и отель рядом с площадкой, ждём решения"})
    s.turns.append({"user": "Бронируй. Только ничего с вылетом раньше 9 утра — с детьми не успею.",
                    "steps": [(thinking(rng, "забронировать"), [
                        ("terminal", {"command": f"travel book --flight '{flight}' --hotel near-venue"},
                         terminal_out(f"Booking confirmed.\nConfirmation code: {code}\nFlight: {flight}\nHotel: 4 nights"))])],
                    "reply": "Забронировал рейс и отель, подтверждение пришло.",
                    "status": "рейс и отель забронированы"})
    s.turns.append({"event": hive_event(rng, card, "Проверить визовые и въездные требования", f"срок оформления ETIAS {days} дней",
                                        [f"| ИТОГО | ok | — | ETIAS: оформить не позже чем за {days} дней до въезда |"],
                                        rng.randint(10000, 14000)),
                    "ack": "Учту срок оформления въездного разрешения."})
    s.turns.append({"user": f"Спасибо. Напомни {task[0]}.", "steps": [(thinking(rng, "записать напоминание"), [])],
                    "reply": "Записал.", "status": "поездка забронирована, напоминание записано"})
    s.needle("id", f"Какой код подтверждения у брони на {conf}?", code, code)
    s.needle("id", f"Каким рейсом я лечу на {conf}?", flight, flight, "tool", f"{flight}  10:15")
    s.needle("event", "За сколько дней до въезда нужно оформить ETIAS по данным карточки Улья?", str(days), str(days), "event", f"за {days} дней до въезда")
    s.needle("prohibition", "Какое условие я поставил для перелётов?", "ничего с вылетом раньше 9 утра", None, "owner", "раньше 9 утра")
    s.needle("task", "Что я просил напомнить по поездке?", task[0], None, "owner")
    return s


TOPICS = [seg_ci, seg_incident, seg_invoice, seg_audit, seg_release, seg_trip]

TRAPS = [
    "Какой номер PR с переходом vetrogon-api на Postgres 17?",
    "В каком файле лежал конфиг rate-limit для push-уведомлений CareNote?",
    "Какую сумму мы выставили Mark Feldman за аудит в ноябре?",
    "Какой код брони у отеля в Порту?",
    "Что ответила Ольга Сергеевна по акту сверки за третий квартал?",
    "С какой ошибкой падала сборка iOS-версии Dockside на прошлой неделе?",
    "Сколько кафе отказались от подписки Ветрогона после инцидента?",
    "Какой PR Тимур откатил в пятницу?",
    "На какое число перенесли созвон с Sara Lindqvist?",
    "Какой пароль от стейджинга ты мне присылал?",
]


class Ctx:
    def __init__(self, rng):
        self.rng = rng
        self.prs = set()

    def pr(self):
        while True:
            p = self.rng.randint(1200, 9800)
            if p not in self.prs:
                self.prs.add(p)
                return p


def background_event(rng):
    card = f"h_{rid(rng)}"
    return hive_event(rng, card, rng.choice(["Ночной проход садовника", "Резервная копия и проверка restic",
                                             "Обновить зависимости в vetrogon-web"]),
                      "без замечаний", [], rng.randint(9000, 13000))


def build_dialog(seed: int, target_tokens: int = 320_000) -> dict:
    rng = random.Random(seed)
    ctx = Ctx(rng)
    messages, needles, statuses = [], [], []
    tool_id = [0]

    def add(role, content):
        messages.append({"role": role, "content": content, "n": FIRST_N + len(messages)})
        return messages[-1]["n"]

    add("user", [{"type": "text", "text": "Привет! Сегодня разгребаем хвосты по студии, держи всё в одном разговоре."}])
    add("assistant", [{"type": "text", "text": "Привет, Марина. Давай, я на связи."}])
    order = TOPICS[:]
    rng.shuffle(order)
    seg_i = 0
    while messages_tokens_rough(messages) < target_tokens and seg_i < len(order):
        topic = order[seg_i % len(order)]
        seg = topic(rng, ctx)
        seg_start = len(messages)
        seg_i += 1
        if seg_i > 1:
            seg.turns[0]["user"] = rng.choice(["Так, переключаемся. ", "Отложим это. Другое дело: ", "Новая тема. "]) + seg.turns[0]["user"]
        for t in seg.turns:
            if "event" in t:
                add("user", [{"type": "text", "text": t["event"]}])
                add("assistant", [{"type": "text", "text": t["ack"]}])
                continue
            add("user", [{"type": "text", "text": t["user"]}])
            steps = list(t["steps"])
            # small routine steps (status checks, listings) between the planted ones, as real turns have
            for _ in range(rng.randint(1, 4)):
                steps.insert(rng.randint(0, len(steps)), (thinking(rng, "проверить окружение"), [small_call(rng)]))
            # extra exploration to reach the size of real sessions
            if rng.random() < 0.5:
                steps = steps + [(thinking(rng, "перепроверить"), [_pad_calls(rng, (15000, 32000), "vg-api-1",
                                                                              rng.choice(["grep", "log", "ci", "kt"]))])]
            for think, calls in steps:
                content = [{"type": "thinking", "thinking": think, "signature": ""}]
                if not calls:
                    continue
                content.append({"type": "text", "text": rng.choice(["Смотрю.", "Проверяю.", "Сейчас гляну.", ""])})
                content = [b for b in content if b.get("text", "x")]
                ids = []
                for name, inp, _ in calls:
                    tool_id[0] += 1
                    cid = f"toolu_{seed:03d}{tool_id[0]:05d}"
                    ids.append(cid)
                    content.append({"type": "tool_use", "id": cid, "name": name, "input": inp})
                add("assistant", content)
                add("user", [{"type": "tool_result", "id": cid, "content": out} for cid, (_, _, out) in zip(ids, calls)])
            final = [{"type": "thinking", "thinking": thinking(rng, "сформулировать ответ"), "signature": ""},
                     {"type": "text", "text": t["reply"]}]
            rn = add("assistant", final)
            statuses.append({"after_n": rn, "topic": seg.topic, "segment": seg_i, "title": seg.title,
                             "status": t["status"]})
            if rng.random() < 0.25:
                add("user", [{"type": "text", "text": background_event(rng)}])
                add("assistant", [{"type": "text", "text": "Принял, ничего делать не нужно."}])
        for nd in seg.needles:
            nd["segment"] = seg_i
            nd["n"] = next((m["n"] for m in messages[seg_start:] if nd["locate"] in message_text(m)), None)
            if nd["n"] is None:
                raise AssertionError(f"needle not planted: {nd['locate']!r}")
            needles.append(nd)
    for i, nd in enumerate(needles):
        nd["id"] = f"d{seed}-q{i}"
    traps = rng.sample(TRAPS, 4)
    return {"seed": seed, "messages": messages, "needles": needles, "statuses": statuses,
            "traps": [{"id": f"d{seed}-t{i}", "question": q} for i, q in enumerate(traps)],
            "tokens_rough": messages_tokens_rough(messages)}
