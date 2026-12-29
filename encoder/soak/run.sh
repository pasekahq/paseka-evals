#!/bin/bash
# The soak on its machine (root or any user), detached by the caller (go.sh start uses
# nohup setsid). usage: run.sh DURATION [soak.py run options...]
#
# Layout under SOAK_ROOT (default: the parent of this directory):
#   harness/   this directory (soak.py, soakstats.py)
#   ci/        the product's ci/ files at the commit under test (garden_e2e.py, garden_e2e_lib.py,
#              garden_run.py, inbox_load.py)
#   bin/       paseka-garden and paseka-garden-embed of that commit (static musl release)
#   data/      paseka-garden-e5-small.paseka-infer and synthetic-664.jsonl
# Results: SOAK_ROOT/results/soak/ (driver.log, soak.json, queries.csv, samples.jsonl, kills.jsonl,
# judge.jsonl, hw/, ...), RUN_DONE at the end. Stop early: touch SOAK_ROOT/results/soak/STOP
# (or SIGTERM to the pid in results/soak/driver.pid); the summary is still written.
set -uo pipefail
H=$(cd "$(dirname "$0")" && pwd)
ROOT=${SOAK_ROOT:-$(dirname "$H")}
R=$ROOT/results/soak
DUR=${1:?usage: run.sh DURATION [options]}; shift
mkdir -p "$R"
exec >> "$R/driver.log" 2>&1
echo "== $(date -u +%FT%TZ) soak $DUR $*"
python3 -I -B "$H/soak.py" run --ci "$ROOT/ci" --bin "$ROOT/bin" \
  --e5 "$ROOT/data/paseka-garden-e5-small.paseka-infer" --texts "$ROOT/data/synthetic-664.jsonl" \
  --work "$ROOT/work" --out "$R" --stop-file "$R/STOP" --duration "$DUR" "$@"
rc=$?
echo "== $(date -u +%FT%TZ) rc=$rc"
touch "$R/RUN_DONE"
