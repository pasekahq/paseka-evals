#!/bin/sh
# One eval run per argument triple (system effort rep), 2 workers each, all in parallel; DONE marks the end.
cd "$(dirname "$0")"
rm -f raw/DONE
for spec in "$@"; do
  set -- $(echo "$spec" | tr ':' ' ')
  python3 -I run.py data/sessions.jsonl "raw/$1-$2-$3.jsonl" --system "$1" --effort "$2" --rep "$3" --workers 2 \
    > "raw/$1-$2-$3.log" 2>&1 &
done
wait
touch raw/DONE
