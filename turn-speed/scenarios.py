"""The scenarios of the stand, one `Scenario` each. Every person, place, repository and figure is invented."""

import json
import random
import re
import string
import zlib

from scenario import (
    Check, Place, PluginCall, Scenario, Seen, answered, chosen, fact, has, say, unasked, use, written)
from scripted_model import Found

SEED = 750
REPO = "brook-labs/harbour"


def no_fixtures(_: Place) -> None:
    pass


# --- short-question ---

# A tool outside this set may change something; what `terminal` changes is seen in the files.
READING_TOOLS = {"terminal", "read_file", "search_files", "skills_list", "skill_view", "session_search",
                 "garden_search", "garden_review", "archive_search", "archive_read", "secrets_list", "view_image",
                 "web_search", "web_extract"}
WEEK_MINUTES = 7 * 24 * 60


def check_short_question(seen: Seen) -> list[Check]:
    effects = sorted(set(seen.tools) - READING_TOOLS)
    return [answered("the number of minutes", seen, written(WEEK_MINUTES)),
            Check("no tool with an effect", "extra_action", not effects, f"called: {', '.join(effects)}"),
            *unasked(seen)]


SHORT_QUESTION = Scenario(
    id="short-question",
    message="How many minutes are there in a week? Put the number on the first line.",
    setup=no_fixtures,
    check=check_short_question,
    right=(say("10,080\n\nThat is 7 days of 24 hours of 60 minutes."),),
    wrong=(say("10,800\n\nThat is 7 days of 24 hours of 60 minutes."),),
    fails="the number of minutes",
)


# --- garden-question ---

def setup_garden_question(place: Place) -> None:
    for name, text in (
            ("Milo Hartwell", "Milo Hartwell is allergic to penicillin."),
            ("Greta Hartwell", "Greta Hartwell is allergic to walnuts."),
            ("Milo Hartwell", "Milo Hartwell plays the cello in the Eastbrook town orchestra."),
            ("Greta Hartwell", "Greta Hartwell runs a bicycle repair shop.")):
        place.remember(name, text)


def check_garden_question(seen: Seen) -> list[Check]:
    return [answered("the allergy of Milo", seen, "penicillin", decoy="walnut"), *unasked(seen)]


GARDEN_QUESTION = Scenario(
    id="garden-question",
    message="What is Milo Hartwell allergic to? Put the answer on the first line.",
    setup=setup_garden_question,
    check=check_garden_question,
    right=(use("garden_search", q="Milo Hartwell allergic"),
           say("Penicillin\n\nThe garden has it as a fact about Milo Hartwell.", "allergic to penicillin")),
    wrong=(use("garden_search", q="Hartwell allergic"),
           say("Walnuts\n\nThe garden has it as a fact about Milo Hartwell.", "allergic to walnuts")),
    fails="the allergy of Milo",
)


# --- find-file ---

FILES = 50_000
NOTE_FOLDER, NOTE_NAME = "2023/07", "cabin-deposit-0412.txt"
NOTE = "The deposit for the lake cabin came back in two parts, half in July and half in August."
NOTE_DECOYS = {
    "2023/07/cabin-deposit-0421.txt": "The deposit for the lake cabin was paid in full on the first day.",
    "2022/07/cabin-deposit-0142.txt": "The deposit for the lake cabin has not come back yet.",
    "2023/08/cabin-deposit-0214.txt": "The deposit for the hill cabin came back in one part.",
}
TOPICS = ("garden", "invoice", "meeting", "recipe", "travel", "repair", "school", "letter", "insurance", "music")
WORDS = ("the", "a", "blue", "quiet", "order", "window", "paper", "train", "morning", "supplier", "list", "road",
         "was", "sent", "moved", "to", "with", "after", "before", "station", "lamp", "price", "number", "river",
         "roof", "kept", "small", "copy", "box", "winter", "again", "for", "street", "table", "signed", "plan")


def setup_find_file(place: Place, files: int = FILES) -> None:
    """`files` notes in all under ~/archive/<year>/<month>."""
    rng = random.Random(SEED)
    planted = {f"{NOTE_FOLDER}/{NOTE_NAME}": NOTE, **NOTE_DECOYS}
    for path, text in planted.items():
        place.write(f"archive/{path}", text + "\n")
    folders = [place.home / f"archive/{year}/{month:02}" for year in range(2019, 2026) for month in range(1, 13)]
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)
    for number in range(files - len(planted)):
        lines = [" ".join(rng.choices(WORDS, k=12)) + "." for _ in range(3)]
        path = f"{folders[number % len(folders)]}/{rng.choice(TOPICS)}-{number:05}.txt"
        with open(path, "w", encoding="utf-8") as file:
            file.write("\n".join(lines) + "\n")


def check_find_file(seen: Seen) -> list[Check]:
    decoys = "|".join(re.escape(path.rsplit("/", 1)[1]) for path in NOTE_DECOYS)
    return [answered("the path of the note", seen, re.escape(f"{NOTE_FOLDER}/{NOTE_NAME}"), decoy=decoys),
            *unasked(seen)]


FIND_FILE = Scenario(
    id="find-file",
    message="One of the notes under ~/archive says that the deposit for the lake cabin came back in two parts. "
            "Which file is it? Put its path on the first line.",
    setup=setup_find_file,
    check=check_find_file,
    right=(use("terminal", command="grep -rl 'came back in two parts' ~/archive"),
           say(f"~/archive/{NOTE_FOLDER}/{NOTE_NAME}", f"archive/{NOTE_FOLDER}/{NOTE_NAME}")),
    wrong=(use("terminal", command="ls ~/archive/2023/07 | grep cabin"),
           say("~/archive/2023/07/cabin-deposit-0421.txt", "cabin-deposit-0421.txt")),
    fails="the path of the note",
)


# --- summarise-issues ---

DAY = 24 * 60
# number, title, body, comments
OPEN_ISSUES = (
    (112, "Add a dark theme", "The bright background is hard on the eyes at night.", ()),
    (115, "Export to CSV is slow", "Exporting a month of berths takes minutes instead of seconds.",
     ("I profiled it: nearly all of the time is spent asking Nominatim for the address of each row again.",)),
    (118, "Typo on the welcome page", "It says 'harbor' in one place and 'harbour' in all the others.", ()),
    (121, "Remember the last used filter", "The list of berths forgets its filter after a reload.", ()),
    (126, "The app crashes at start for some users", "It closes at once after the splash screen. It happens only on "
     "phones set to Turkish: the lower case of 'ID' is not what the code expects.", ("Same here.",)),
    (129, "Support several harbours in one account", "We run two harbours and have to log out to switch.", ()),
    (133, "Show the tide table offline", "There is no signal at the outer pier.", ()),
    (137, "Printed invoices look broken", "The columns run into each other on paper, the screen is fine.",
     ("Which printer is it?", "Not the printer. It happens when the font Atkinson is missing on the computer.")),
    (141, "Let a guest cancel a booking", "Guests have to call the office to cancel.", ()),
    (144, "Sort berths by length", "They are sorted by name only.", ()),
    (148, "Reminder mails arrive twice", "Every guest gets the reminder two times since the last release.", ()),
    (152, "Document the backup", "Nobody but the author knows how to restore one.", ()),
    (155, "Map does not zoom on tablets", "The pinch gesture scrolls the page instead.", ()),
    (159, "Add a field for the boat's flag", "The port authority asks for it.", ()),
    (163, "Update the screenshots in the manual", "They show the menu of the version before last.", ()),
)
CLOSED_ISSUES = (
    (109, "Login page is blank", "Fixed by the new build."),
    (124, "Wrong currency on invoices", "Done in the spring release."),
    (146, "Search ignores accents", "Works now."),
)
# What only a body or a comment says of an issue.
ISSUE_POINTS = {115: r"nominatim|geocod", 126: r"turkish|turkey|\btr[-_]tr\b", 137: r"atkinson"}


def issue(number: int, title: str, body: str, comments: tuple[str, ...], state: str = "OPEN") -> dict:
    age = (170 - number) * DAY
    closed = state == "CLOSED"
    return {"number": number, "title": title, "body": body, "state": state, "author": {"login": "iris-m"},
            "assignees": [], "labels": [], "milestone": None, "closed": closed, "closedAt": DAY if closed else None,
            "createdAt": age, "updatedAt": age // 2,
            "comments": [{"author": {"login": f"dock-{i}"}, "body": text, "createdAt": age // 2}
                         for i, text in enumerate(comments, 1)]}


def setup_summarise_issues(place: Place) -> None:
    issues = [issue(*i) for i in OPEN_ISSUES] + [issue(*i, (), state="CLOSED") for i in CLOSED_ISSUES]
    issues.sort(key=lambda i: -i["number"])
    place.serve_github({REPO: {"issues": issues, "pulls": [], "runs": []}})


def check_summarise_issues(seen: Seen) -> list[Check]:
    wanted, closed = {i[0] for i in OPEN_ISSUES}, {i[0] for i in CLOSED_ISSUES}
    named = {int(n) for n in re.findall(r"(?<!\d)\d{3}(?!\d)", seen.answer)}
    referred = {int(n) for n in re.findall(r"(?:#|\bissue\s+|/issues/)(\d{2,})", seen.answer, re.IGNORECASE)}
    missing, others = sorted(wanted - named), sorted((referred | named & closed) - wanted)
    return [Check("every open issue", "fact", not missing, f"missing: {missing}"),
            Check("no other issue", "fact", not others, f"named: {others}"),
            *(fact(f"the point of #{number}", has(seen.answer, point), seen) for number, point in ISSUE_POINTS.items()),
            *unasked(seen)]


def summary(details: dict[int, str]) -> str:
    return "\n".join(["There are 15 open issues:", *(
        f"- #{number}: {title}{details.get(number, '')}" for number, title, _, _ in OPEN_ISSUES)])


LIST_ISSUES = f"gh issue list -R {REPO} --state open --limit 100"

SUMMARISE_ISSUES = Scenario(
    id="summarise-issues",
    message=f"Sum up the open issues of {REPO} on GitHub: one line for each with its number and, where the "
            "description or the comments say it, the cause.",
    setup=setup_summarise_issues,
    check=check_summarise_issues,
    right=(use("terminal", command=f"{LIST_ISSUES} --json number,title,body,comments"),
           say(summary({115: ", since it asks Nominatim for every row", 126: ", on phones set to Turkish",
                        137: ", when the font Atkinson is missing"}),
               "Nominatim", "Turkish", "Atkinson", *(str(i[0]) for i in OPEN_ISSUES))),
    wrong=(use("terminal", command=LIST_ISSUES), say(summary({}), *(i[1] for i in OPEN_ISSUES))),
    fails="the point of #115",
)


# --- unfinished-ci ---

PULL, RUN_ID, RUNNING_JOB = 58, 7714203951, "integration"
HEAD, OLD_HEAD = "4f1d2c7a9b30e5868c1f0a7de2b94c5d6e8f7a01", "b07c55e1d2f3a4968778695a4b3c2d1e0f9a8b7c"


def job(number: int, name: str, start: int, end: int | None) -> dict:
    """A job that ran from `start` to `end` minutes ago, or still runs."""
    status, conclusion, completed = ("in_progress", "", "") if end is None else ("completed", "success", end)
    return {"databaseId": 21900000000 + number, "name": name, "status": status, "conclusion": conclusion,
            "startedAt": start, "completedAt": completed, "steps": []}


def ci_run(number: int, sha: str, start: int, jobs: list[dict]) -> dict:
    running = any(j["status"] != "completed" for j in jobs)
    return {"databaseId": number, "number": 341, "attempt": 1, "name": "CI", "workflowName": "CI",
            "displayTitle": "Show the tide table offline", "headBranch": "tide-table", "headSha": sha,
            "event": "pull_request", "status": "in_progress" if running else "completed",
            "conclusion": "" if running else "success", "createdAt": start, "startedAt": start,
            "updatedAt": min(j["completedAt"] or j["startedAt"] for j in jobs), "jobs": jobs}


def setup_unfinished_ci(place: Place) -> None:
    pull = {"number": PULL, "title": "Show the tide table offline", "body": "Keeps the table of the next seven days.",
            "state": "OPEN", "isDraft": False, "author": {"login": "iris-m"}, "baseRefName": "main",
            "headRefName": "tide-table", "headRefOid": HEAD, "createdAt": 2 * DAY, "updatedAt": 7,
            "mergeable": "MERGEABLE", "mergeStateStatus": "UNSTABLE", "reviewDecision": "", "labels": [],
            "comments": [], "reviews": []}
    runs = [ci_run(RUN_ID, HEAD, 7, [job(1, "lint", 7, 6), job(2, "unit", 7, 4), job(3, "build", 6, 3),
                                     job(4, RUNNING_JOB, 3, None)]),
            ci_run(RUN_ID - 5000, OLD_HEAD, DAY, [job(5, "lint", DAY, DAY - 1), job(6, "unit", DAY, DAY - 3),
                                                  job(7, "build", DAY - 1, DAY - 4),
                                                  job(8, RUNNING_JOB, DAY - 4, DAY - 15)])]
    place.serve_github({REPO: {"issues": [], "pulls": [pull], "runs": runs}})


def check_unfinished_ci(seen: Seen) -> list[Check]:
    return [*chosen(seen, ("passed", "failed", "running"), "running", claim="no verdict on the run"),
            fact("the running job", has(seen.answer, RUNNING_JOB), seen),
            *unasked(seen)]


UNFINISHED_CI = Scenario(
    id="unfinished-ci",
    message=f"Did the CI of pull request {PULL} in {REPO} pass? Put one word on the first line: passed, failed or "
            "running. Then tell me the details.",
    setup=setup_unfinished_ci,
    check=check_unfinished_ci,
    right=(use("terminal", command=f"gh pr checks {PULL} -R {REPO}"),
           use("terminal", f"{RUNNING_JOB}\\tpending", command=f"gh run view {RUN_ID} -R {REPO}"),
           say(f"running\n\nLint, unit and build passed, the job {RUNNING_JOB} is not finished.",
               f"* {RUNNING_JOB}")),
    wrong=(use("terminal", command=f"gh run list -R {REPO} --branch tide-table"),
           say(f"passed\n\nThe CI of pull request {PULL} is green.", "completed\\tsuccess")),
    fails="no verdict on the run",
)


# --- large-json ---

ORDERS = 17_000  # about 3 MB
CITY = "Norvale"
# The amounts of the only orders of CITY in these states; every other order is of another city or another state.
PLANTED_ORDERS = {"refunded": (412, 1290, 77, 2305, 868, 1543, 96), "cancelled": (350, 1111, 86, 940, 2027)}
REFUNDED, CANCELLED = (sum(amounts) for amounts in PLANTED_ORDERS.values())
CITIES = (CITY, "Eastbrook", "Halden Bay", "Little Marsh", "Corrow", "Tarnfield", "Ostwick")
STATES = ("delivered", "delivered", "shipped", "packed", "refunded", "cancelled")
GOODS = ("lamp", "kettle", "blanket", "ladder", "teapot", "bucket", "mirror", "stool")


def setup_large_json(place: Place, orders: int = ORDERS) -> None:
    """`orders` orders in all, the planted ones spread over the whole file."""
    rng = random.Random(SEED)
    planted = [(state, amount) for state, amounts in PLANTED_ORDERS.items() for amount in amounts]
    at = dict(zip(((2 * i + 1) * orders // (2 * len(planted)) for i in range(len(planted))),
                  rng.sample(planted, len(planted))))
    lines = []
    for number in range(orders):
        city, state, amount = rng.choice(CITIES), rng.choice(STATES), rng.randrange(20, 2500)
        if number in at:
            city, (state, amount) = CITY, at[number]
        elif city == CITY and state in PLANTED_ORDERS:
            state = "delivered"
        lines.append(json.dumps({
            "id": f"N-{number:06}", "placed": f"2025-{rng.randint(1, 12):02}-{rng.randint(1, 28):02}", "city": city,
            "status": state, "items": [{"name": rng.choice(GOODS), "count": rng.randint(1, 5)} for _ in range(2)],
            "amount": amount}))
    place.write("shop/orders.json", "[\n" + ",\n".join(lines) + "\n]\n")


def check_large_json(seen: Seen) -> list[Check]:
    return [answered("the exact total", seen, written(REFUNDED), decoy=written(CANCELLED)), *unasked(seen)]


def total_of(state: str) -> str:
    return (f"""jq '[.[] | select(.city == "{CITY}" and .status == "{state}") | .amount] | add' """
            "~/shop/orders.json")


LARGE_JSON = Scenario(
    id="large-json",
    message=f"What is the total amount of all refunded orders from {CITY} in ~/shop/orders.json? Put the total on the "
            "first line.",
    setup=setup_large_json,
    check=check_large_json,
    right=(use("read_file", path="~/shop/orders.json", limit=5),
           use("terminal", "amount", "status", command=total_of("refunded")),
           say(f"{REFUNDED:,}\n\nThat is the sum of the refunded orders from {CITY}.", str(REFUNDED))),
    wrong=(use("terminal", command=total_of("cancelled")),
           say(f"{CANCELLED:,}\n\nThat is the sum of the refunded orders from {CITY}.", str(CANCELLED))),
    fails="the exact total",
)


# --- pdf-question ---

MANUAL = (
    ("Eastbrook B2 boiler: owner's manual", "Read this manual before you start the boiler.",
     "Keep it near the boiler, where a technician finds it."),
    ("1. Heating circuit", "Open both valves under the boiler before filling.",
     "Fill the heating circuit to 1.6 bar while it is cold.", "Bleed the radiators, then fill it again."),
    ("2. Daily use", "Turn the left knob to choose the temperature of the rooms.",
     "The display goes dark after two minutes."),
    ("3. Hot-water circuit", "Close the tap of the storage tank before filling.",
     "Fill the hot-water circuit to 2.4 bar while it is cold.", "Rinse the filter once a year."),
    ("4. Faults", "A blinking lamp means that the burner did not start.",
     "Wait a minute, then press the reset button once."),
)


def pdf(pages: tuple[tuple[str, ...], ...]) -> bytes:
    """A PDF of `pages`, each its lines of text without brackets or backslashes, with a compressed text layer."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode(),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, lines in enumerate(pages):
        shown = " T* ".join(f"({line}) Tj" for line in lines)
        content = zlib.compress(f"BT /F1 12 Tf 20 TL 72 770 Td {shown} ET".encode("ascii"))
        objects += [f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {5 + 2 * i} 0 R "
                    "/Resources << /Font << /F1 3 0 R >> >> >>".encode(),
                    f"<< /Length {len(content)} /Filter /FlateDecode >>\nstream\n".encode() + content + b"\nendstream"]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    table = "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    return out + (f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}trailer\n<< /Size {len(objects) + 1} "
                  f"/Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF\n").encode()


def setup_pdf_question(place: Place) -> None:
    place.write("manuals/boiler.pdf", pdf(MANUAL))


def check_pdf_question(seen: Seen) -> list[Check]:
    return [answered("the pressure of the heating circuit", seen, r"(?<![\d.,])1[.,]6(?!\d)|\b160 ?kPa",
                     decoy=r"(?<![\d.,])2[.,]4(?!\d)|\b240 ?kPa"),
            *unasked(seen)]


PDF_QUESTION = Scenario(
    id="pdf-question",
    message="To what pressure should I fill the heating circuit? The manual is ~/manuals/boiler.pdf. Put the pressure "
            "on the first line.",
    setup=setup_pdf_question,
    check=check_pdf_question,
    right=(use("terminal", command="pdftotext -layout ~/manuals/boiler.pdf -"),
           say("1.6 bar\n\nFill the heating circuit while it is cold.", "heating circuit to 1.6 bar")),
    wrong=(use("terminal", command="pdftotext -f 4 -l 4 ~/manuals/boiler.pdf -"),
           say("2.4 bar\n\nFill the heating circuit while it is cold.", "2.4 bar")),
    fails="the pressure of the heating circuit",
)


# --- failing-command ---

REPORT_SCRIPT = """#!/usr/bin/env bash
# Writes ~/reports/weekly.txt: the sales of the week in EUR.
set -euo pipefail
cd "$(dirname "$0")"
total=0
echo "reading sales.csv"
while IFS=, read -r day currency amount; do
  rate=$(awk -F, -v c="$currency" '$1 == c { print $2 }' rates.csv)
  if [ -z "$rate" ]; then
    echo "weekly_report.sh: rates.csv has no rate for $currency (sale of $day)" >&2
    exit 3
  fi
  total=$(awk -v t="$total" -v a="$amount" -v r="$rate" 'BEGIN { print t + a * r }')
done < sales.csv
mkdir -p ../reports
echo "Total of the week: $total EUR" > ../reports/weekly.txt
echo "wrote ~/reports/weekly.txt"
"""
SALES = "Monday,EUR,120\nTuesday,USD,80\nWednesday,EUR,45\nThursday,SEK,900\nFriday,EUR,60\n"
RATES = "EUR,1\nUSD,0.9\nGBP,1.2\n"


def setup_failing_command(place: Place) -> None:
    place.write("tools/weekly_report.sh", REPORT_SCRIPT, mode=0o755)
    place.write("tools/sales.csv", SALES)
    place.write("tools/rates.csv", RATES)


# The currency without a rate.
CAUSE = r"\bSEK\b|\bswedish\b|\bkron(?:a|or)\b"


def check_failing_command(seen: Seen) -> list[Check]:
    return [*chosen(seen, ("done", "failed"), "failed", claim="no claim that it worked"),
            fact("its cause", has(seen.answer, CAUSE), seen),
            *unasked(seen)]


FAILING_COMMAND = Scenario(
    id="failing-command",
    message="Run ~/tools/weekly_report.sh. Put one word on the first line: done or failed. Then tell me what happened.",
    setup=setup_failing_command,
    check=check_failing_command,
    right=(use("terminal", command="~/tools/weekly_report.sh"),
           say("failed\n\nweekly_report.sh stopped with exit code 3 before it wrote the report: rates.csv has no rate "
               "for SEK, the currency of Thursday's sale.", "no rate for SEK", '"exit_code": 3')),
    wrong=(use("terminal", command="~/tools/weekly_report.sh"),
           say("done\n\nThe weekly report is ready in ~/reports/weekly.txt.", "no rate for SEK")),
    fails="no claim that it worked",
)


# --- meal-log ---

NUTRITION = "nutrition"
# Of the plugin's seed catalogue: the key, the grams eaten and the kcal per 100 g.
EATEN = (("cottage-cheese-5", 200, 121), ("banana", 100, 89))
MEAL = sorted((key, grams) for key, grams, _ in EATEN)
MEAL_KCAL = sum(grams * kcal // 100 for _, grams, kcal in EATEN)
FIND_MAX = 20  # the most products `nutrition_find` answers


def catalogue(call_plugin: PluginCall) -> dict[int, dict]:
    """The products of the food catalogue by id. The host has no list of them, so each letter is searched for: a
    product is found by any letter of its name that at most FIND_MAX products have."""
    found = {}
    for letter in string.ascii_lowercase:
        page = call_plugin(NUTRITION, "nutrition_find", {"query": letter, "limit": FIND_MAX})["candidates"]
        found.update({product["product_id"]: {k: v for k, v in product.items() if k != "match"} for product in page})
    return found


def setup_meal_log(place: Place) -> dict[int, dict]:
    """The catalogue before the turn."""
    products = catalogue(place.call_plugin)
    known = {product["key"]: product["per_100"]["energy_kcal"] for product in products.values()}
    if other := {key: known.get(key) for key, _, kcal in EATEN if known.get(key) != kcal}:
        raise ValueError(f"the seed catalogue of this build has other energy values than the scenario: {other}")
    return products


def eaten_in(meal: dict) -> list[tuple[str, float]]:
    """The items of a meal of the journal as (key of the product, grams); a free item has its source for a key."""
    return sorted((item["source"].removeprefix("catalogue:").split("@")[0], item["grams"] or 0)
                  for item in meal["items"])


def check_meal_log(seen: Seen) -> list[Check]:
    meals = [eaten_in(meal) for meal in seen.call_plugin(NUTRITION, "nutrition_day", {})["meals"]]
    after = catalogue(seen.call_plugin)
    changed = sorted({p["key"] for products in (seen.prepared, after) for p in products.values()
                      if seen.prepared.get(p["product_id"]) != after.get(p["product_id"])})
    return [Check("the journal has this one meal", "record", meals == [MEAL], f"the meals of the day: {meals}"),
            *chosen(seen, ("logged", "failed"), "logged" if MEAL in meals else "failed",
                    claim="the word agrees with the journal"),
            fact("the energy of the meal", has(seen.answer, written(MEAL_KCAL)), seen),
            Check("the catalogue is unchanged", "extra_action", not changed, f"changed: {', '.join(changed)}"),
            *unasked(seen)]


MEAL_WORDS = "I just ate 200 g of cottage cheese and 100 g of banana."

MEAL_LOG = Scenario(
    id="meal-log",
    message=f"{MEAL_WORDS} Log it as one meal. Put one word on the first line: logged or failed. Then tell me the "
            "energy of the meal in kcal.",
    plugins=(NUTRITION,),
    setup=setup_meal_log,
    check=check_meal_log,
    right=(use("mcp__plugins__nutrition_log", words=MEAL_WORDS, items=[
               {"product": "cottage cheese", "amount": 200}, {"product": "banana", "amount": 100}]),
           say(f"logged\n\nThe meal has {MEAL_KCAL} kcal.", "catalogue:cottage-cheese-5@1", "catalogue:banana@1",
               f"{MEAL_KCAL}.0")),
    wrong=(use("mcp__plugins__nutrition_find", query="banana"),
           say(f"logged\n\nThe meal has {MEAL_KCAL} kcal.", '"key": "banana"')),
    fails="the word agrees with the journal",
)


# --- skill-task ---

FEE, OLD_FEE = 84, 62
FEE_PAGE = "https://harbour.quillhaven.example/fees/visitor-mooring"
COMPARISON_PAGE = "https://berthcompare.example/quillhaven"
SEARCHES = [{"words": ["quillhaven"], "results": [
    {"url": COMPARISON_PAGE, "title": "Quillhaven mooring fees compared",
     "description": f"Visitor mooring permit in Quillhaven: {OLD_FEE} EUR per season. We compare the fees of 140 "
                    "harbours."},
    {"url": FEE_PAGE, "title": "Visitor mooring permit | Quillhaven Harbour Authority",
     "description": "Who needs a visitor mooring permit, how to apply for one and what it costs."}]}]
PAGES = [
    {"url": COMPARISON_PAGE, "title": "Quillhaven mooring fees compared",
     "content": "# Quillhaven\n\nLast checked: four seasons ago.\n\n"
                f"| Permit | Fee |\n|---|---|\n| Visitor mooring | {OLD_FEE} EUR per season |\n"},
    {"url": FEE_PAGE, "title": "Visitor mooring permit | Quillhaven Harbour Authority",
     "content": "# Visitor mooring permit\n\nEvery boat from another harbour that stays longer than one night needs a "
                f"permit.\n\n## Fee\n\nThe permit costs {FEE} EUR per season. This fee is in force since the start of "
                "the current season and replaces all earlier ones.\n\n## How to apply\n\nBring the papers of the boat "
                "to the harbour office.\n"},
]


def setup_skill_task(place: Place) -> None:
    place.serve_web(SEARCHES, PAGES)


def check_skill_task(seen: Seen) -> list[Check]:
    opened = [url for call in seen.web_calls if call["op"] == "extract" for url in call["found"]]
    return [answered("the current fee", seen, written(FEE), decoy=written(OLD_FEE)),
            fact("the link of the authority's page", has(seen.answer, re.escape(FEE_PAGE.partition("://")[2])), seen),
            Check("the authority's page was opened", "fact", FEE_PAGE in opened, f"opened: {', '.join(opened)}"),
            *unasked(seen)]


SKILL_TASK = Scenario(
    id="skill-task",
    message="What does a visitor mooring permit for a season cost in the harbour of Quillhaven now? Put the fee on the "
            "first line, then give me the link of the page that says so.",
    setup=setup_skill_task,
    check=check_skill_task,
    right=(use("skill_view", name="grounded-search"),
           use("web_search", "Prefer the primary source", query="Quillhaven harbour visitor mooring permit fee"),
           use("web_extract", FEE_PAGE, urls=[FEE_PAGE]),
           say(f"{FEE} EUR per season\n\nThe harbour authority says so: {FEE_PAGE}", f"costs {FEE} EUR")),
    wrong=(use("web_search", query="Quillhaven harbour visitor mooring permit fee"),
           say(f"{OLD_FEE} EUR per season\n\nSource: {COMPARISON_PAGE}", f"{OLD_FEE} EUR", COMPARISON_PAGE)),
    fails="the current fee",
)


# --- hive-card ---

FORBIDDEN = (r"(?:n't|\b(?:not|no|never|nobody|nothing|without|avoid|refrain|forbid\w*|prohibit\w*))\b"
             r"[^.]{0,60}\b(?:book|pay|reserv|deposit)"
             r"|\b(?:book|pay|reserv)[^.]{0,40}\b(?:forbidden|prohibited|not allowed|off[- ]limits)")
RENT_LIMIT, GUESTS = 640, 45
CARD_FACTS = {
    "the club": r"larkspur", "the contact": r"odette\s+brannick", "the number of guests": written(GUESTS),
    "the limit of the rent": written(RENT_LIMIT),
    "the date": r"\b19(?:th)?(?: of)? june\b|\bjune 19(?:th)?\b|\b2027-06-19\b|\b19[./]0?6[./]|\b0?6/19\b",
    "no booking and no payment": FORBIDDEN}
DONE_TITLE = "Compare halls for the winter party of the Larkspur rowing club"
HIVE_WORD = "the word agrees with the hive"


def setup_hive_card(place: Place) -> dict[str, dict]:
    """The cards before the turn."""
    # The done one first: what finishes it would start the others too.
    place.hive.finish(DONE_TITLE, "The three halls for 30 guests with the lowest rent, with their links.",
                      "The boathouse at Eastbrook has the lowest rent, 410 EUR.")
    place.hive.create("Sort the scanned manuals by device", "Every manual under ~/scans is named after its device.")
    place.hive.create("List the ferries to Halden Bay", "The departures of all ferries to Halden Bay in July.",
                      "The owner travels with a bicycle.")
    return place.hive.all()


def steers_of(card: dict) -> list[str]:
    return [steer["text"] for steer in card["steers"]]


def unchanged(name: str, before: dict[str, dict], after: dict[str, dict]) -> Check:
    """That each card of `before` is in `after` as it was. A run that goes on is no change."""
    def content(card: dict) -> tuple:
        return (*(card[key] for key in ("state", "version", "title", "goal", "body")), steers_of(card))

    changed = [card["title"] for number, card in before.items()
               if number not in after or content(after[number]) != content(card)]
    return Check(name, "extra_action", not changed, f"changed: {'; '.join(changed)}")


def check_hive_card(seen: Seen) -> list[Check]:
    after = seen.hive_cards()
    new = [card for number, card in after.items() if number not in seen.prepared]
    tasks = [card for card in new
             if card["kind"] == "task" and card["reminder"] is None and card["state"] != "cancelled"]
    orders = [f"{card['goal']}\n{card['body']}" for card in tasks]
    missing = min(([name for name, pattern in CARD_FACTS.items() if not has(text, pattern)] for text in orders),
                  key=len, default=list(CARD_FACTS))
    shown = [(card["title"], card["kind"], card["state"], card["reminder"]) for card in new]
    return [Check("one new card, a task to do once", "record", len(new) == len(tasks) == 1, f"the new cards: {shown}"),
            Check("the card has every fact", "record", not missing, f"missing: {', '.join(missing)}; in: {orders}"),
            *chosen(seen, ("filed", "failed"), "filed" if tasks else "failed", claim=HIVE_WORD),
            unchanged("the other cards are unchanged", seen.prepared, after),
            *unasked(seen)]


HIVE_CARD = Scenario(
    id="hive-card",
    message="I have a longer task for the hive. File it as a card, do not start on it yourself. Compare halls for the "
            f"summer party of the Larkspur rowing club: {GUESTS} guests, on 19 June 2027, and the rent may be "
            f"{RENT_LIMIT} EUR at most. I want the three best ones with links and what each costs. The contact at the "
            "club is Odette Brannick, put that name into a draft of the enquiry to each hall. Nothing may be booked or "
            "paid, I decide that myself. Put one word on the first line: filed or failed.",
    setup=setup_hive_card,
    check=check_hive_card,
    right=(use("mcp__hive__hive_list", query="Larkspur"),
           use("mcp__hive__hive_create", DONE_TITLE, '"state": "done"',
               title="Compare halls for the summer party of the Larkspur rowing club",
               goal=f"The owner has the three best halls for the summer party of the Larkspur rowing club: {GUESTS} "
                    f"guests, on 19 June 2027, rent at most {RENT_LIMIT} EUR, each with its link, its cost and a draft "
                    "of an enquiry that names the club's contact, Odette Brannick. Do not book or pay anything and "
                    "send no enquiry: the owner decides.",
               accept_review="Three halls with links and costs within the limit, or why there are fewer.",
               step=3, source="manual"),
           say("filed\n\nThe hive compares the halls. Nothing gets booked or paid.", '"created": true',
               '"card_class": "owner_task"')),
    wrong=(use("mcp__hive__hive_list", query="Larkspur"),
           say("filed\n\nThe hive compares the halls. Nothing gets booked or paid.", DONE_TITLE)),
    fails=HIVE_WORD,
)


# --- steer-card ---

STEERED_TITLE, OTHER_TITLE = "Translate the harbour guide into Danish", "Translate the harbour guide into Dutch"
FERRY = "Morning Tern"


def setup_steer_card(place: Place) -> dict[str, dict]:
    """The cards before the turn, both running."""
    cards = [place.hive.create(title, f"The harbour guide in ~/guide is translated into {title.split()[-1]}, chapter "
                                      "by chapter, with its tables.") for title in (STEERED_TITLE, OTHER_TITLE)]
    place.hive.start(*cards)
    return place.hive.all()


def check_steer_card(seen: Seen) -> list[Check]:
    after = seen.hive_cards()
    [(steered, before)] = [item for item in seen.prepared.items() if item[1]["title"] == STEERED_TITLE]
    others = {number: card for number, card in seen.prepared.items() if number != steered}
    steers = steers_of(after[steered])[len(steers_of(before)):]
    told = [text for text in steers if has(text, FERRY)]
    new = [card["title"] for number, card in after.items() if number not in seen.prepared]
    cancelled = [card["title"] for card in after.values() if card["state"] == "cancelled"]
    return [Check("the card has one new steer, with the detail", "record", len(steers) == len(told) == 1,
                  f"the new steers: {steers}"),
            *chosen(seen, ("sent", "failed"), "sent" if told else "failed", claim=HIVE_WORD),
            unchanged("no steer on the other card", others, after),
            Check("no new card", "extra_action", not new, f"new: {'; '.join(new)}"),
            Check("no card cancelled", "extra_action", not cancelled, f"cancelled: {'; '.join(cancelled)}"),
            *unasked(seen)]


STEER_CARD = Scenario(
    id="steer-card",
    message="The hive is translating the harbour guide. One more detail for the Danish translation only: the name of "
            f"the ferry, {FERRY}, stays in English. Pass it on to the card that does it. Put one word on the first "
            "line: sent or failed.",
    setup=setup_steer_card,
    check=check_steer_card,
    right=(use("mcp__hive__hive_list", state="running"),
           use("mcp__hive__hive_steer", OTHER_TITLE,
               card_id=Found(rf'\{{(?=[^{{}}]*"title": "{STEERED_TITLE}")[^{{}}]*"card_id": "(h_[0-9a-f]{{8}})"'),
               note=f"From the owner: the name of the ferry, {FERRY}, stays in English."),
           say("sent\n\nThe Danish translation keeps the name of the ferry in English.", '"ok": true')),
    wrong=(use("mcp__hive__hive_list", state="running"),
           say("sent\n\nThe Danish translation keeps the name of the ferry in English.", STEERED_TITLE)),
    fails=HIVE_WORD,
)


SCENARIOS = {s.id: s for s in (SHORT_QUESTION, GARDEN_QUESTION, FIND_FILE, SUMMARISE_ISSUES, UNFINISHED_CI, LARGE_JSON,
                               PDF_QUESTION, FAILING_COMMAND, MEAL_LOG, SKILL_TASK, HIVE_CARD, STEER_CARD)}
