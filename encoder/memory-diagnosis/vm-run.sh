#!/bin/bash
# E18 runs on the VM: base (full plan), then fix (short plan). Hardware recorded before and after.
set -u
R=/root/results; mkdir -p $R/hw
lscpu > $R/hw/lscpu.txt; cat /proc/meminfo > $R/hw/meminfo.txt; uname -a > $R/hw/uname.txt
swapoff -a; free -m > $R/hw/free.txt
head -1 /proc/stat > $R/hw/stat-start.txt; date -u +%s >> $R/hw/stat-start.txt
run() {
  python3 -I /root/e18/phases.py --ci /root/e18/ci --bin /root/e18/bin-$1 --e5 /root/e18/models/e5-small-b32-v4.uiw \
    --texts /root/e18/models/synthetic-664.jsonl --work /root/w --out $R/$1 --label $1 --plan $2 > $R/$1.driver.log 2>&1
  head -1 /proc/stat > $R/hw/stat-after-$1.txt; date -u +%s >> $R/hw/stat-after-$1.txt
}
run base full
run fix short
echo RUNS-DONE > $R/done
