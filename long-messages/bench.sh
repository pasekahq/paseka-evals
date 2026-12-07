#!/usr/bin/env bash
# Latency and quality of the fast variants on 1, 2 and 3 cores of the eval server.
#
#   bench.sh SET OUTDIR [CORES...]
#
# For each core count c it starts a pool of POOL garden daemons (default 3) on one frozen store,
# every daemon, its embedder helper and the client pinned with taskset to cores 0..c-1, then runs
# every variant in the modes seq (one daemon, sub-queries one after another), par (sub-queries
# spread over the pool, the stand-in for a worker pool inside one daemon) and batch (one
# search_batch request: one embedder call for all sub-queries; needs garden-batch-experiment.patch).
#
# Environment: EVAL_DIR (default /root/eval) holds paseka-garden, paseka-garden-embed, the model
# directory and the store named by paseka.toml; the pool's configs are written next to it.
set -euo pipefail
SET=$1
OUT=$2
shift 2
CORES=("${@:-1 2 3}")
[ "${#CORES[@]}" -eq 1 ] && read -r -a CORES <<< "${CORES[0]}"
EVAL_DIR=${EVAL_DIR:-/root/eval}
POOL=${POOL:-3}
HERE=$(cd "$(dirname "$0")" && pwd)
RUN=/run/paseka-eval
mkdir -p "$OUT" "$RUN"
chmod 700 "$RUN"

stop_pool() {
  pkill -f "paseka-garden serve" || true
  for _ in $(seq 50); do pgrep -f "paseka-garden serve" >/dev/null || break; sleep 0.2; done
}

start_pool() {
  local cpus=$1 socks=()
  for i in $(seq 1 "$POOL"); do
    local cfg="$EVAL_DIR/pool-$i.toml" sock="$RUN/garden-$i.sock"
    # Each daemon renders its own core profile: a shared core_file races between the daemons.
    sed -e "s#^socket = \"/run/paseka/garden.sock\"#socket = \"$sock\"#" \
        -e "s#^socket = \"/run/paseka/inbox.sock\"#socket = \"$RUN/inbox-$i.sock\"#" \
        -e "s#^core_file = \"\(.*\)\.md\"#core_file = \"\1-pool-$i.md\"#" \
        "$EVAL_DIR/paseka.toml" > "$cfg"
    # Every stream redirected: a daemon must not hold the pipe of the $(start_pool) substitution.
    (cd "$EVAL_DIR" && PASEKA_CONFIG="$cfg" exec taskset -c "$cpus" ./paseka-garden serve) \
        > "$OUT/garden-$i.log" 2>&1 < /dev/null &
    socks+=("$sock")
  done
  for s in "${socks[@]}"; do
    for _ in $(seq 300); do [ -S "$s" ] && break; sleep 0.2; done
    python3 -I - "$s" <<'EOF'
import json, socket, sys, time
for _ in range(300):
    try:
        s = socket.socket(socket.AF_UNIX); s.connect(sys.argv[1])
        s.sendall(b"POST /v1/health HTTP/1.1\r\nHost: g\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
        buf = b""
        while (c := s.recv(65536)): buf += c
        if json.loads(buf.partition(b"\r\n\r\n")[2]).get("dense") == "ready": sys.exit(0)
    except OSError:
        pass
    time.sleep(0.5)
sys.exit("daemon not ready: " + sys.argv[1])
EOF
  done
  (IFS=,; echo "${socks[*]}")
}

for c in "${CORES[@]}"; do
  cpus="0-$((c - 1))"
  stop_pool
  socks=$(start_pool "$cpus")
  echo "cores $c ($cpus): pool $socks" >&2
  taskset -c "$cpus" python3 -I "$HERE/run.py" fast --set "$SET" --socks "$socks" --tag "c$c" \
      --out "$OUT/fast-c$c.jsonl"
done
stop_pool
