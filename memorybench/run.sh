#!/bin/sh
# Usage: run.sh RUN_ID BENCHMARK SELECTION_FILE [extra memorybench args]
# All model calls (night gardener, answering model, judge) go through the qb gateway of this
# account, whichever login the gateway holds.
# MB_ANSWER and MB_JUDGE are the answering model and the judge as ROUTE=MODEL: a route of the gateway and the model
# it must run. The run does not start when a route runs another model; logs/RUN_ID.models.json keeps what ran.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
E=${PASEKA_EVAL_ROOT:-$HOME/.local/state/paseka/evals/memory-v0.2-2026-12}
RUN_ID=$1; BENCH=$2; SEL=$3; shift 3
cd "$E/src/memorybench"
export ANTHROPIC_BASE_URL=http://127.0.0.1:18790/v1
ANTHROPIC_API_KEY=$(cat "$HOME/.config/paseka/secrets/hive-gateway.token"); export ANTHROPIC_API_KEY
unset CLAUDE_CODE_OAUTH_TOKEN OPENAI_API_KEY
export MEMORYBENCH_SKIP_LLM_RETRIEVAL=1
export MEMORYBENCH_QUESTION_IDS_FILE="$SEL"
export LONGMEMEVAL_FILE=longmemeval_oracle.json
MB_ANSWER=${MB_ANSWER:-small=claude-sonnet-5-6}; MB_JUDGE=${MB_JUDGE:-small=claude-sonnet-5-6}
mkdir -p "$E/logs"
python3 -I "$HERE/route_model.py" "$MB_ANSWER" "$MB_JUDGE" >"$E/logs/$RUN_ID.models.json"
exec nice -n 10 "$E/src/tools/node_modules/.bin/bun" run src/index.ts run -p paseka -b "$BENCH" \
  -j "route:${MB_JUDGE%%=*}" -m "route:${MB_ANSWER%%=*}" -r "$RUN_ID" "$@" >>"$E/logs/$RUN_ID.log" 2>&1
