"""`site poll`: the host's half of the site's runs (see `site.py`), run every few minutes by a Hive script series.

1. Each open issue of the evals repository labelled `site-run` carries one request in a fenced JSON block,
   `{"subeval": ID, "request": ID}` and optionally `"input"` (the snapshot set the sub-eval reads, see
   `site.check_input`), written by the site. A request of a `host` sub-eval becomes a Hive card
   (idempotency key `site-run-<request>-<sub-eval>`, so a second poll finds the same card); any other request
   is closed as failed with the reason. An input `{"kind": "fresh"}` (`site.FRESH`) waits first: the site
   started the sub-eval's fresh part (`site.fresh_part`, a runner run keeping its output stage) in the same
   request; once that stage is in the pre-release site-runs the poller dispatches snapshot-build.yml (build id
   `<request>fresh`), and once the set `snapshots-site-<request>` is published the card is made on it
   (`fresh_input`). A failed part or build closes the issue as failed.
2. The card's state is mirrored on the issue: label `site-run:card` while it waits or runs; when it is done and
   the asset `<request>-<sub-eval>.jsonl` is on the pre-release `site-runs`, label `site-run:done` and the issue
   closes; a card that is done without the asset, cancelled or blocked closes it as `site-run:failed`.
   A GitHub call that failed (`GhError`: a 5xx, no connection, a refused login or limit) says nothing about the
   request, so it never closes an issue; the next poll tries again.
3. When the newest asset of `site-runs`, or the newest published `snapshots-*` release, is newer than the newest
   run of the site's deploy workflow on main, the deploy workflow is dispatched, so the new figures and input
   sets reach the site without waiting for its hourly poll. A deploy that failed is started again after a pause
   that doubles with each failure (`DEPLOY_PAUSE_S`, `DEPLOY_PAUSE_MAX_S`).
4. An error of one request (the Hive refused its card, its comment or label could not be written) goes to stderr
   and the command ends with exit 2, after the other requests and the rebuild had their turn. A request left open
   because GitHub did not answer about it is no error.

The GitHub calls go through the host's `gh` (the owner's login stays on the host); the Hive through
`paseka-hive`. Nothing here calls a model.
"""

import hashlib
import json
import re
import subprocess
import time
from datetime import datetime, timezone

from evals import InputError, plan, site

HTTP_STATUS = re.compile(r"\bHTTP (\d{3})\b")  # gh's stderr: `gh: Not Found (HTTP 404)`, `gh: HTTP 502`
BLOCK = re.compile(r"```json\s*(\{.*?\})\s*```", re.S)
FRESH_BUILD = "fresh"  # the id of the snapshot build of a fresh chain: <request>fresh
FRESH_PATIENCE_S = 3 * 3600  # a part that has not started a run by then never will
CARD, DONE, FAILED = f"{site.LABEL}:card", f"{site.LABEL}:done", f"{site.LABEL}:failed"
FINAL_BAD = ("cancelled", "blocked")
DEPLOY = "deploy.yml"
CEILING = 80
DEPLOY_PAUSE_S = 600  # after a failed deploy of the site; doubled by each further failure, up to the maximum
DEPLOY_PAUSE_MAX_S = 6 * 3600


class GhError(InputError):
    """A failed `gh api` call; `status` is GitHub's HTTP status, None when no answer came."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status

    @property
    def refused(self) -> bool:
        """GitHub refused this very call and will again; a login, a rate limit or a timeout is not the call's."""
        return self.status is not None and 400 <= self.status < 500 and self.status not in (401, 403, 408, 429)


class Gh:
    """`gh api` with JSON in and out."""

    def api(self, path: str, method: str = "GET", fields: dict | None = None):
        cmd = ["gh", "api", "-X", method, path]
        data = None
        if fields is not None:
            cmd += ["--input", "-"]
            data = json.dumps(fields)
        try:
            out = subprocess.run(cmd, input=data, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired as e:
            raise GhError(f"gh api {method} {path}: no answer in {e.timeout:g} s") from e
        if out.returncode != 0:
            status = HTTP_STATUS.search(out.stderr)
            raise GhError(f"gh api {method} {path}: {out.stderr.strip()[:300]}", int(status[1]) if status else None)
        return json.loads(out.stdout) if out.stdout.strip() else None


class Hive:
    def __init__(self, command: str):
        self.command = command.split()

    def create(self, **kw) -> dict:
        cmd = self.command + ["create", "--json"]
        for k, v in kw.items():
            cmd += [f"--{k.replace('_', '-')}", str(v)]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired as e:
            raise InputError(f"paseka-hive create: no answer in {e.timeout:g} s") from e
        except OSError as e:
            raise InputError(f"paseka-hive create: cannot run {self.command[0]}: {e.strerror}") from e
        if out.returncode != 0:
            raise InputError(f"paseka-hive create: {out.stderr.strip()[:300]}")
        try:
            card = json.loads(out.stdout)
            return {**card, "id": card["id"], "state": card["state"]}
        except (ValueError, KeyError, TypeError) as e:
            raise InputError(f"paseka-hive create: the answer is not a card: {out.stdout.strip()[:300]}") from e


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
    if not isinstance(req["subeval"], str) or not isinstance(req["request"], str):
        raise InputError("subeval and request of the request block must be strings")
    return req


def released_pin(repo: str, tag: str, fetcher=site.fetch_index) -> tuple[str, dict] | None:
    """The pin line of the published set `tag` of `repo` (its index.json's sha256) and the index, None when it is
    not published."""
    try:
        body = fetcher(f"{site.DOWNLOAD}/{repo}/releases/download/{tag}/index.json")
    except OSError:
        return None
    try:
        index = json.loads(body)
    except ValueError as e:
        raise InputError(f"{tag}: index.json is not JSON: {e}") from e
    return f"{repo} {tag} {hashlib.sha256(body).hexdigest()}", index


def _unix(at: str) -> float:
    """The unix time of a GitHub timestamp."""
    return datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def _runs(gh, repo: str, workflow: str, title: str) -> list[dict]:
    """The runs of `workflow` titled `title`, newest first."""
    runs = gh.api(f"repos/{repo}/actions/workflows/{workflow}/runs?per_page=100") or {}
    return [r for r in runs.get("workflow_runs") or [] if r.get("display_title") == title]


def fresh_input(regs, gh, repo: str, req: dict, issue: dict, published: dict, now: float,
                fetcher=site.fetch_index) -> tuple[dict | None, str]:
    """The snapshot input of a request with a fresh input, and what the chain is at: (input, "") once the set the
    fresh part's kept stage became is published; (None, why) while the part runs or the set is built (dispatching
    snapshot-build.yml once the stage is kept); InputError when the part or the build failed."""
    _, u = site.subevals(regs)[req["subeval"]]
    part = site.fresh_part(regs, u)
    request = req["request"]
    build = site.snapshot_route(regs, request + FRESH_BUILD, request, part["id"])
    found = released_pin(repo, build["tag"], fetcher)
    if found is not None:
        pin, index = found
        inp = {"kind": "snapshot", "pin_line": pin, "stage": u["input_stage"]}
        name = next((s.get("name") for s in index.get("snapshots") or [] if s.get("stage") == u["input_stage"]), None)
        if not name:
            raise InputError(f"набор {build['tag']} из выхода «{part['id']}» без стадии {u['input_stage']}")
        return {**inp, "name": name}, ""
    kept = build["stage_assets"].split() + [build["meta_asset"]]
    if all(a in published for a in kept):
        title = f"snapshot-build {build['request']} {request} {part['id']}"
        runs = _runs(gh, repo, "snapshot-build.yml", title)
        if not runs:
            gh.api(f"repos/{repo}/dispatches", "POST", {"event_type": "snapshot-build", "client_payload": {
                "request": build["request"], "source": request, "subeval": part["id"]}})
            return None, f"{part['id']} kept {u['input_stage']}: snapshot-build {build['request']} dispatched"
        if runs[0].get("status") == "completed" and runs[0].get("conclusion") != "success":
            raise InputError(f"сборка набора {build['tag']} из выхода «{part['id']}» упала: {runs[0].get('html_url')}")
        return None, f"snapshot-build {build['request']} of {part['id']} {runs[0].get('status')}"
    runs = _runs(gh, repo, "site-run.yml", f"site-run {request} {part['id']}")
    if runs and runs[0].get("status") == "completed":
        if runs[0].get("conclusion") != "success":
            raise InputError(f"свежий прогон «{part['id']}» этого запроса упал: {runs[0].get('html_url')}")
        if all(a in assets(gh, repo) for a in kept):  # uploaded after this poll read the release
            return None, f"{part['id']} kept {u['input_stage']}: the next poll dispatches its snapshot-build"
        raise InputError(f"свежий прогон «{part['id']}» прошёл, но не сохранил {', '.join(kept)} в {site.RELEASE}")
    created = issue.get("created_at") or ""
    age = now - _unix(created) if created else 0
    if not runs and age > FRESH_PATIENCE_S:
        raise InputError(f"свежий прогон «{part['id']}» этого запроса так и не начался")
    return None, f"waiting for the fresh run of {part['id']} ({runs[0].get('status') if runs else 'not started'})"


def card_fields(regs, req: dict, issue_url: str, repo: str) -> dict:
    """The `paseka-hive create` options of the card of one host request; `req["fresh"]`, when set, the part whose
    kept output its (resolved) input is."""
    r = site.route(regs, req["subeval"], req["request"], req.get("input"))
    if r["launch"] != "host":
        raise InputError(f"sub-eval {r['subeval']} launches on {r['launch']}, not on the host")
    e, u = site.subevals(regs)[r["subeval"]]
    t = plan.tokens(u)
    cost = "оценки нет" if t is None else f"около {t:,} токенов".replace(",", " ")
    asset = r["asset"]
    outs = u.get("output_stages") or []
    kept = site.kept_assets(r["request"], u["id"], outs)
    meta = f"{r['request']}-{u['id']}-{outs[-1]}.json" if outs else ""
    if r["pin_line"]:
        name = (f"снапшот {r['snapshot']}" if r["snapshot"] else
                f"снапшот стадии {r['stage']} из index.json этого набора")
        given = ("свежий прогон части «" + req["fresh"] + "» этого же запроса, его выход собран в этот набор"
                 if req.get("fresh") else "выбран на сайте" if req.get("input") else
                 "по умолчанию из реестра (default_pin)")
        inp = (f"Вход: стадия {r['stage']} набора снапшотов `{r['pin_line']}` ({given}), {name}; скачать "
               f"`python3 -I memorybench/publish.py fetch --pin-line '{r['pin_line']}' --dest DIR` и гнать на нём, "
               f"а не на другом наборе ({u['input']}). У каждой записи input_snapshot ровно "
               f"{r['snapshot'] or 'имя этой стадии ' + r['stage'] + ' в index.json набора'}, output_snapshot — "
               f"снапшот этого прогона, на котором посчитана цифра (поля snapshot нет). ")
        if outs == ["S4", "S5"]:
            inp += (f"Стадии S4 и S5 прогона собрать из его каталога MemoryBench: "
                    f"`python3 -I memorybench/snapshots.py answers --root RUN_ROOT --meta RUN_META.json --input-set DIR "
                    f"--pin-line '{r['pin_line']}' --out STAGES [--run <прогон набора>=<прогон MemoryBench>]` "
                    f"(RUN_META — метаданные этого прогона: run.class model-stage, его модели и прогоны набора); "
                    f"записи — `python3 -I memorybench/analyze.py --records FILE --meta RUN_META.json --index "
                    f"STAGES/index.json --input-stage S3 <прогоны MemoryBench>`. Загрузить в пре-релиз {site.RELEASE} "
                    f"ассетами {kept[0]} (STAGES/S4.tar.gz), {kept[1]} (STAGES/S5.tar.gz) и {meta} (STAGES/S5.json): "
                    f"из них кнопка «Сделать снапшот» соберёт набор. ")
        elif outs:
            inp += (f"Свои стадии {', '.join(outs)} прогона упаковать по одной (`python3 -I memorybench/snapshots.py "
                    f"pack --dir <каталог стадии> --out FILE`) и загрузить в пре-релиз {site.RELEASE} ассетами "
                    f"{', '.join(kept)} и {meta} (имя, родитель и pin_line входа). ")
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
        for a in kept + ([meta] if meta else []):
            accept += f" && {names} | grep -qxF '{a}'"
    # the content, on a file: a download that fails or an asset without a record must not pass for a good one
    # (inside the directory: the Hive stops a card whose check fails twice with the same output, so no path of it there)
    check = (f"trap 'rm -rf \"$d\"' EXIT; cd \"$d\" && git clone -q --depth 1 https://github.com/{repo} evals && "
             f"gh release download {site.RELEASE} -R {repo} -p '{asset}' -O '{asset}' && "
             f"grep -q '[^[:space:]]' '{asset}' && evals/paseka-evals records validate '{asset}' && "
             f"evals/paseka-evals registry check --records '{asset}'")
    if r["snapshot"]:
        check += (" && python3 -I -c 'import json, sys; sys.exit(any(json.loads(x)[\"input_snapshot\"] != sys.argv[1] "
                  f"for x in open(sys.argv[2], encoding=\"utf-8\") if x.strip()))' '{r['snapshot']}' '{asset}'")
    accept += f" && d=$(mktemp -d) && ( {check} )"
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
    """Name -> updated_at of the assets of the pre-release site-runs; empty when it does not exist (a 404)."""
    try:
        rel = gh.api(f"repos/{repo}/releases/tags/{site.RELEASE}")
    except GhError as e:
        if e.status != 404:
            raise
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


def _follow(regs, gh, hive, repo: str, issue: dict, published: dict, now: float, fetcher, dry_run: bool,
            out: list[str]) -> dict:
    """One request: refuse it, wait for its fresh chain, or make its card and mirror the card's state. Returns the
    assets of site-runs, read again when the card is done and `published` does not have its asset."""
    try:
        req = parse(issue.get("body"))
        if req.get("input") == site.FRESH:
            if dry_run:
                out.append(f"#{issue['number']}: would follow the fresh chain of {req['subeval']}")
                return published
            if req["subeval"] not in site.subevals(regs):
                raise InputError(f"no sub-eval {req['subeval']}")
            inp, why = fresh_input(regs, gh, repo, req, issue, published, now, fetcher)
            if inp is None:
                out.append(f"#{issue['number']}: {why}")
                return published
            _, u = site.subevals(regs)[req["subeval"]]
            req = {**req, "input": inp, "fresh": site.fresh_part(regs, u)["id"]}
        fields = card_fields(regs, req, issue["html_url"], repo)
    except InputError as e:
        if isinstance(e, GhError) and not e.refused:
            out.append(f"#{issue['number']}: left open for the next poll: {e}")
        else:
            _close(gh, repo, issue, FAILED, f"Запрос не принят: {e}", dry_run, out)
        return published
    if dry_run:
        out.append(f"#{issue['number']}: would create or follow card {fields['idem']}")
        return published
    card = hive.create(**fields)
    if CARD not in _labels(issue):
        gh.api(f"repos/{repo}/issues/{issue['number']}/comments", "POST",
               {"body": f"Карточка Улья {card['id']} поставлена (hive-card: {card['id']})."})
        gh.api(f"repos/{repo}/issues/{issue['number']}/labels", "POST", {"labels": [CARD]})
        out.append(f"#{issue['number']}: card {card['id']} {card['state']}")
    asset = site.asset_name(req["request"], req["subeval"])
    if card["state"] == "done":
        if asset not in published:  # the card may have uploaded it after this poll read the release
            try:
                published = assets(gh, repo)
            except GhError as e:
                out.append(f"#{issue['number']}: left open for the next poll: {e}")
                return published
        if asset in published:
            _close(gh, repo, issue, DONE, f"Готово: карточка {card['id']}, записи в ассете {asset}.", False, out)
        else:
            _close(gh, repo, issue, FAILED, f"Карточка {card['id']} закончилась без ассета {asset}.", False, out)
    elif card["state"] in FINAL_BAD:
        _close(gh, repo, issue, FAILED, f"Карточка {card['id']}: {card['state']}.", False, out)
    return published


def _rebuild(gh, repo: str, site_repo: str, published: dict, now: float, dry_run: bool, out: list[str]) -> None:
    """Dispatch the site's deploy when an asset or a snapshot set is newer than its last deploy. Each failed deploy
    since that asset or set doubles the pause before the next one: what broke it is most likely still there."""
    candidates = [(t, what) for t, what in ((max(published.values(), default=None), "site-runs asset"),
                                            (newest_snapshot_set(gh, repo), "snapshots-* release")) if t]
    if not candidates:
        return
    newest, what = max(candidates)
    runs = gh.api(f"repos/{site_repo}/actions/workflows/{DEPLOY}/runs?branch=main&per_page=20") or {}
    runs = [r for r in runs.get("workflow_runs") or [] if r["event"] != "pull_request"]
    started = [r["created_at"] for r in runs if r.get("conclusion") not in ("cancelled", "failure")]
    if started and max(started) >= newest:
        return
    since = f"site: newest {what} {newest} after the last deploy {max(started, default='-')}"
    failed = [r["created_at"] for r in runs if r.get("conclusion") == "failure" and r["created_at"] >= newest]
    if failed:
        due = _unix(max(failed)) + min(DEPLOY_PAUSE_S * 2 ** (len(failed) - 1), DEPLOY_PAUSE_MAX_S)
        if now < due:
            out.append(f"{since}: {len(failed)} failed since, no {DEPLOY} before "
                       f"{datetime.fromtimestamp(due, timezone.utc):%Y-%m-%dT%H:%M:%SZ}")
            return
    out.append(f"{since}: dispatch {DEPLOY}")
    if not dry_run:
        gh.api(f"repos/{site_repo}/actions/workflows/{DEPLOY}/dispatches", "POST", {"ref": "main"})


def poll(regs, gh, hive, repo: str, site_repo: str, dry_run: bool = False, now: float | None = None,
         fetcher=site.fetch_index) -> tuple[list[str], list[str]]:
    """(what was done, errors). An error of one request, or of the rebuild, does not keep the rest from its turn;
    when the open issues or the release site-runs cannot be read, the poll itself fails with InputError."""
    out: list[str] = []
    errors: list[str] = []
    now = time.time() if now is None else now
    issues = gh.api(f"repos/{repo}/issues?labels={site.LABEL}&state=open&per_page=50") or []
    published = assets(gh, repo)
    for issue in issues:
        if "pull_request" in issue:
            continue
        try:
            published = _follow(regs, gh, hive, repo, issue, published, now, fetcher, dry_run, out)
        except InputError as e:
            errors.append(f"#{issue['number']}: {e}")
    try:
        _rebuild(gh, repo, site_repo, published, now, dry_run, out)
    except InputError as e:
        errors.append(f"site: {e}")
    return out, errors
