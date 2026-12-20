"""`site poll`: the host's half of the site's runs (see `site.py`), run every few minutes by a Hive script series.

1. Each open issue of the evals repository labelled `site-run` carries one request in a fenced JSON block,
   `{"subeval": ID, "request": ID}` and optionally `"input"` (the snapshot set the sub-eval reads, see
   `site.check_input`), written by the site. A request of a `host` sub-eval becomes a Hive card
   (idempotency key `site-run-<request>-<sub-eval>`, so a second poll finds the same card); any other request
   is closed as failed with the reason.
2. The card's state is mirrored on the issue: label `site-run:card` while it waits or runs; when it is done and
   the asset `<request>-<sub-eval>.jsonl` is on the pre-release `site-runs`, label `site-run:done` and the issue
   closes; a card that is done without the asset, cancelled or blocked closes it as `site-run:failed`.
3. When the newest asset of `site-runs`, or the newest published `snapshots-*` release, is newer than the newest
   run of the site's deploy workflow on main, the deploy workflow is dispatched, so the new figures and input
   sets reach the site without waiting for its hourly poll.

The GitHub calls go through the host's `gh` (the owner's login stays on the host); the Hive through
`paseka-hive`. Nothing here calls a model.
"""

import json
import re
import subprocess

from evals import InputError, plan, site

BLOCK = re.compile(r"```json\s*(\{.*?\})\s*```", re.S)
CARD, DONE, FAILED = f"{site.LABEL}:card", f"{site.LABEL}:done", f"{site.LABEL}:failed"
FINAL_BAD = ("cancelled", "blocked")
DEPLOY = "deploy.yml"
CEILING = 80


class Gh:
    """`gh api` with JSON in and out."""

    def api(self, path: str, method: str = "GET", fields: dict | None = None):
        cmd = ["gh", "api", "-X", method, path]
        data = None
        if fields is not None:
            cmd += ["--input", "-"]
            data = json.dumps(fields)
        out = subprocess.run(cmd, input=data, capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            raise InputError(f"gh api {method} {path}: {out.stderr.strip()[:300]}")
        return json.loads(out.stdout) if out.stdout.strip() else None


class Hive:
    def __init__(self, command: str):
        self.command = command.split()

    def create(self, **kw) -> dict:
        cmd = self.command + ["create", "--json"]
        for k, v in kw.items():
            cmd += [f"--{k.replace('_', '-')}", str(v)]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if out.returncode != 0:
            raise InputError(f"paseka-hive create: {out.stderr.strip()[:300]}")
        return json.loads(out.stdout)


def parse(body: str | None) -> dict:
    """The request of an issue body; InputError when it has none."""
    m = BLOCK.search(body or "")
    if not m:
        raise InputError("the issue has no ```json request block")
    try:
        req = json.loads(m.group(1))
    except json.JSONDecodeError as e:
        raise InputError(f"the request block is not JSON: {e}") from e
    if not isinstance(req, dict) or not {"subeval", "request"} <= set(req) <= {"subeval", "request", "input"}:
        raise InputError("the request block is not exactly {subeval, request} and an optional input")
    return req


def card_fields(regs, req: dict, issue_url: str, repo: str) -> dict:
    """The `paseka-hive create` options of the card of one host request."""
    r = site.route(regs, req["subeval"], req["request"], req.get("input"))
    if r["launch"] != "host":
        raise InputError(f"sub-eval {r['subeval']} launches on {r['launch']}, not on the host")
    e, u = site.subevals(regs)[r["subeval"]]
    t = plan.tokens(u)
    cost = "оценки нет" if t is None else f"около {t:,} токенов".replace(",", " ")
    asset = r["asset"]
    kept = f"{r['request']}-{u['id']}-S4S5.tar.gz"
    if r["pin_line"]:
        name = (f"снапшот {r['snapshot']}" if r["snapshot"] else
                f"снапшот стадии {r['stage']} из index.json этого набора")
        given = "выбран на сайте" if req.get("input") else "по умолчанию из реестра (default_pin)"
        inp = (f"Вход: стадия {r['stage']} набора снапшотов `{r['pin_line']}` ({given}), {name}; скачать "
               f"`python3 -I memorybench/publish.py fetch --pin-line '{r['pin_line']}' --dest DIR` и гнать на нём, "
               f"а не на другом наборе ({u['input']}). У каждой записи поле snapshot ровно "
               f"{r['snapshot'] or 'имя этой стадии ' + r['stage'] + ' в index.json набора'}. "
               f"Свои стадии S4 и S5 прогона (каталоги bench-answers-* и bench-verdicts-* со snapshot.json) сложить "
               f"одним архивом: `python3 -I memorybench/snapshots.py pack --dir DIR --out {kept}`, где DIR держит оба "
               f"каталога, и загрузить ассетом {kept} в пре-релиз {site.RELEASE}. ")
    else:
        inp = f"Вход: {u['input']}. "
    goal = (
        f"Прогнать подъевал {u['id']} (евал {e['id']}) реестра {repo}: запрос с сайта Пасеки, {issue_url}. "
        f"{inp}Модель: {u['model']}, {cost}. "
        f"Процедура подъевала в {repo} (README репозитория и каталога евала; прошлый прогон назван в run.source "
        f"его записей в results/metrics/). "
        f"Ограничения: только подписка Влада через qb-шлюз хоста, без чужой квоты; перед стартом недельный расход "
        f"подписки ниже {CEILING}% (иначе RESULT: needs-owner без прогона); живой сад, архив и инбокс владельца не "
        f"трогать, только чистый стек (memorybench/pstack.py) на свежей Пасеке; денег не тратить. "
        f"Результат: записи paseka-metric этого прогона (run.source = эта карточка), проверенные "
        f"`./paseka-evals records validate FILE` и `./paseka-evals registry check --records FILE` (подъевал {u['id']}), "
        f"загрузить ассетом {asset} в пре-релиз {site.RELEASE} репозитория {repo}: файл с именем ровно {asset}, "
        f"`gh release upload {site.RELEASE} {asset} -R {repo}`. "
        f"Коммитить в main и мержить ничего не нужно."
    )
    names = f"gh release view {site.RELEASE} -R {repo} --json assets --jq '.assets[].name'"
    accept = f"test -s REPORT.md && {names} | grep -qxF '{asset}'"
    if r["pin_line"]:
        accept += f" && {names} | grep -qxF '{kept}'"
    if r["snapshot"]:
        accept += (f" && gh release download {site.RELEASE} -R {repo} -p '{asset}' -O - | python3 -I -c "
                   f"'import json, sys; sys.exit(any(json.loads(x)[\"snapshot\"] != sys.argv[1] for x in sys.stdin "
                   f"if x.strip()))' '{r['snapshot']}'")
    return {"title": f"Прогон евала {u['id']} (кнопка на сайте)", "goal": goal, "acceptance": accept, "step": 3,
            "kind": "owner_task",
            "source": f"site-run:{r['request']}", "created_by": "site-run",
            "idem": f"site-run-{r['request']}-{u['id']}"}


def _labels(issue: dict) -> set[str]:
    return {lb["name"] for lb in issue.get("labels") or []}


def _close(gh, repo: str, issue: dict, label: str, text: str, dry_run: bool, out: list[str]) -> None:
    out.append(f"#{issue['number']}: {label}: {text}")
    if dry_run:
        return
    gh.api(f"repos/{repo}/issues/{issue['number']}/comments", "POST", {"body": text})
    gh.api(f"repos/{repo}/issues/{issue['number']}/labels", "POST", {"labels": [label]})
    gh.api(f"repos/{repo}/issues/{issue['number']}", "PATCH", {"state": "closed"})


def assets(gh, repo: str) -> dict[str, str]:
    """Name -> updated_at of the assets of the pre-release site-runs; empty when it does not exist."""
    try:
        rel = gh.api(f"repos/{repo}/releases/tags/{site.RELEASE}")
    except InputError:
        return {}
    return {a["name"]: a["updated_at"] for a in rel.get("assets") or []}


def newest_snapshot_set(gh, repo: str) -> str | None:
    """published_at of the newest published `snapshots-*` release of the evals repository, None without one."""
    try:
        rels = gh.api(f"repos/{repo}/releases?per_page=50") or []
    except InputError:
        return None
    return max((r["published_at"] for r in rels if r.get("tag_name", "").startswith("snapshots-")
                and not r.get("draft") and r.get("published_at")), default=None)


def poll(regs, gh, hive, repo: str, site_repo: str, dry_run: bool = False) -> list[str]:
    out: list[str] = []
    issues = gh.api(f"repos/{repo}/issues?labels={site.LABEL}&state=open&per_page=50") or []
    published = assets(gh, repo)
    for issue in issues:
        if "pull_request" in issue:
            continue
        try:
            req = parse(issue.get("body"))
            fields = card_fields(regs, req, issue["html_url"], repo)
        except InputError as e:
            _close(gh, repo, issue, FAILED, f"Запрос не принят: {e}", dry_run, out)
            continue
        if dry_run:
            out.append(f"#{issue['number']}: would create or follow card {fields['idem']}")
            continue
        card = hive.create(**fields)
        if CARD not in _labels(issue):
            gh.api(f"repos/{repo}/issues/{issue['number']}/comments", "POST",
                   {"body": f"Карточка Улья {card['id']} поставлена (hive-card: {card['id']})."})
            gh.api(f"repos/{repo}/issues/{issue['number']}/labels", "POST", {"labels": [CARD]})
            out.append(f"#{issue['number']}: card {card['id']} {card['state']}")
        asset = site.asset_name(req["request"], req["subeval"])
        if card["state"] == "done":
            if asset in published:
                _close(gh, repo, issue, DONE, f"Готово: карточка {card['id']}, записи в ассете {asset}.", False, out)
            else:
                _close(gh, repo, issue, FAILED, f"Карточка {card['id']} закончилась без ассета {asset}.", False, out)
        elif card["state"] in FINAL_BAD:
            _close(gh, repo, issue, FAILED, f"Карточка {card['id']}: {card['state']}.", False, out)
    candidates = [(t, what) for t, what in ((max(published.values(), default=None), "site-runs asset"),
                                            (newest_snapshot_set(gh, repo), "snapshots-* release")) if t]
    if candidates:
        newest, what = max(candidates)
        runs = gh.api(f"repos/{site_repo}/actions/workflows/{DEPLOY}/runs?branch=main&per_page=20") or {}
        started = [r["created_at"] for r in runs.get("workflow_runs") or []
                   if r["event"] != "pull_request" and r.get("conclusion") not in ("cancelled", "failure")]
        if not started or max(started) < newest:
            out.append(f"site: newest {what} {newest} after the last deploy {max(started, default='-')}: "
                       f"dispatch {DEPLOY}")
            if not dry_run:
                gh.api(f"repos/{site_repo}/actions/workflows/{DEPLOY}/dispatches", "POST", {"ref": "main"})
    return out
