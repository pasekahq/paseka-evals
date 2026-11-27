#!/bin/bash
# E18 fix verification runs, interleaved: base, fix, base, fix (a fresh store each). Hardware before/after.
set -u
R=/root/results; mkdir -p $R/hw
lscpu > $R/hw/lscpu.txt; uname -a > $R/hw/uname.txt
swapoff -a; free -m > $R/hw/free.txt; cat /proc/meminfo > $R/hw/meminfo.txt; df -h / > $R/hw/df.txt
head -1 /proc/stat > $R/hw/stat-start.txt; date -u +%s >> $R/hw/stat-start.txt
run() { # label runindex plan-args
  rm -rf /root/w; mkdir -p /root/w
  python3 -I /root/e18/fix/fixrun.py --ci /root/e18/ci --bin /root/e18/bin-$1 --e5 /root/e18/models/e5-small-b32-v4.uiw \
    --texts /root/e18/models/synthetic-664.jsonl --work /root/w --out $R/$1-$2 --label $1 $3 > $R/$1-$2.driver.log 2>&1
  head -1 /proc/stat > $R/hw/stat-after-$1-$2.txt; date -u +%s >> $R/hw/stat-after-$1-$2.txt
}
if [ "${1:-}" = smoke ]; then run base smoke "--fill 100 --len 120 --reps 1 --settle 10 --restarts 1"; echo SMOKE-DONE > $R/smoke.done; exit; fi
A="--len 240 --reps 2"; run base 1 "$A"; run fix 1 "$A"; run base 2 "$A"; run fix 2 "$A"
echo RUNS-DONE > $R/done
