"""`site poll`: the host's half of the site's runs (see `site.py`), run every few minutes by a Hive script series.

1. Each open issue of the evals repository labelled `site-run` carries one request in a fenced JSON block,
   `{"subeval": ID, "request": ID}`, written by the site. A request of a `host` sub-eval becomes a Hive card
   (idempotency key `site-run-<request>-<sub-eval>`, so a second poll finds the same card); any other request
   is closed as failed with the reason.
2. The card's state is mirrored on the issue: label `site-run:card` while it waits or runs; when it is done and
   the asset `<request>-<sub-eval>.jsonl` is on the pre-release `site-runs`, label `site-run:done` and the issue
   closes; a card that is done without the asset, cancelled or blocked closes it as `site-run:failed`.
3. When the newest asset of `site-runs` is newer than the newest run of the site's deploy workflow on main, the
   deploy workflow is dispatched, so the new figures reach the site without waiting for its hourly poll.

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
    if not isinstance(req, dict) or set(req) != {"subeval", "request"}:
        raise InputError("the request block is not exactly {subeval, request}")
    return req


def card_fields(regs, req: dict, issue_url: str, repo: str) -> dict:
    """The `paseka-hive create` options of the card of one host request."""
    r = site.route(regs, req["subeval"], req["request"])
    if r["launch"] != "host":
        raise InputError(f"sub-eval {r['subeval']} launches on {r['launch']}, not on the host")
    e, u = site.subevals(regs)[r["subeval"]]
    t = plan.tokens(u)
    cost = "оценки нет" if t is None else f"около {t:,} токенов".replace(",", " ")
    asset = r["asset"]
    goal = (
        f"Прогнать подъевал {u['id']} (евал {e['id']}) реестра {repo}: запрос с сайта Пасеки, {issue_url}. "
        f"Вход: {u['input']}. Модель: {u['model']}, {cost}. "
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
    accept = (f"test -s REPORT.md && gh release view {site.RELEASE} -R {repo} --json assets --jq '.assets[].name' "
              f"| grep -qxF '{asset}'")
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
    newest = max(published.values(), default=None)
    if newest:
        runs = gh.api(f"repos/{site_repo}/actions/workflows/{DEPLOY}/runs?branch=main&per_page=20") or {}
        started = [r["created_at"] for r in runs.get("workflow_runs") or []
                   if r["event"] != "pull_request" and r.get("conclusion") not in ("cancelled", "failure")]
        if not started or max(started) < newest:
            out.append(f"site: newest site-runs asset {newest} after the last deploy {max(started, default='-')}: "
                       f"dispatch {DEPLOY}")
            if not dry_run:
                gh.api(f"repos/{site_repo}/actions/workflows/{DEPLOY}/dispatches", "POST", {"ref": "main"})
    return out
