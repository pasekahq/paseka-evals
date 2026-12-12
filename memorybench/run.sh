#!/bin/sh
# Usage: run.sh RUN_ID BENCHMARK SELECTION_FILE [extra memorybench args]
# All model calls (night gardener, answering model, judge) go through the qb gateway of this
# account, i.e. the owner's personal Max login anthropic-1; never the work key.
set -eu
E=/home/dev/.local/state/paseka/evals/memory-v0.2-2026-12
RUN_ID=$1; BENCH=$2; SEL=$3; shift 3
cd "$E/src/memorybench"
export ANTHROPIC_BASE_URL=http://127.0.0.1:18790/v1
ANTHROPIC_API_KEY=$(cat "$HOME/.config/paseka/secrets/hive-gateway.token"); export ANTHROPIC_API_KEY
unset CLAUDE_CODE_OAUTH_TOKEN OPENAI_API_KEY
export MEMORYBENCH_SKIP_LLM_RETRIEVAL=1
export MEMORYBENCH_QUESTION_IDS_FILE="$SEL"
export LONGMEMEVAL_FILE=longmemeval_oracle.json
mkdir -p "$E/logs"
exec nice -n 10 "$E/src/tools/node_modules/.bin/bun" run src/index.ts run -p paseka -b "$BENCH" \
  -j sonnet-5.5 -m sonnet-5.5 -r "$RUN_ID" "$@" >>"$E/logs/$RUN_ID.log" 2>&1
