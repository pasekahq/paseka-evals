#!/bin/bash
# earworm on the VPS: FLEURS ru/en 200 clips, 1 thread and all cores, plus Opus 24k (telegram) for ru.
set -u
S=/tmp/claude-1013/-home-hermes/a0e27e2e-9946-408a-a5f5-0ae4ff5c2cdb/scratchpad
E=$S/repos/earworm; W=$S/stt; cd $W
export PATH=$W/go/bin:$PATH GOPATH=$W/gopath GOCACHE=$W/gocache GOFLAGS=-mod=mod
(cd $E && CGO_ENABLED=0 go build -o $W/earworm ./cmd/earworm) || exit 1
lscpu | grep -E "Model name|^CPU\(s\)" > env.txt; grep -o -w -E "avx2|avx512f|avx512_vnni|avx512bw" /proc/cpuinfo | sort -u | tr '\n' ' ' >> env.txt; echo >> env.txt
for l in ru_ru en_us; do [ -f fleurs-$l/refs.tsv ] || python3 -I $E/tools/wer/prepare_fleurs.py --out fleurs-$l --n 200 --lang $l; done
# telegram-like: opus 24k round trip
mkdir -p fleurs-ru_ru-tg/wav; cp fleurs-ru_ru/refs.tsv fleurs-ru_ru-tg/
for f in fleurs-ru_ru/wav/*.wav; do b=$(basename $f .wav); [ -f fleurs-ru_ru-tg/wav/$b.wav ] && continue
  ffmpeg -loglevel error -y -i $f -ac 1 -ar 48000 -c:a libopus -b:a 24k /tmp/ew-$$.ogg && ffmpeg -loglevel error -y -i /tmp/ew-$$.ogg -ac 1 -ar 16000 fleurs-ru_ru-tg/wav/$b.wav; done; rm -f /tmp/ew-$$.ogg
run() { tag=$1 model=$2 set=$3 procs=$4 jobs=$5
  GOMAXPROCS=$procs /usr/bin/time -f "%e s wall, %M KB maxrss" ./earworm transcribe -model $model -j $jobs $set/wav/*.wav > hyp-$tag.raw 2> log-$tag.txt
  sed 's|^.*/||; s|\.wav\t|\t|' hyp-$tag.raw > hyp-$tag.tsv
  echo "== $tag"; tail -2 log-$tag.txt; python3 -I $E/tools/wer/wer.py --refs $set/refs.tsv --hyps hyp-$tag.tsv 2>&1 | tail -2; }
run v3-ru-1t gigaam-v3-ctc-ru-int8.ewm fleurs-ru_ru 1 1
run v3-ru-tg-1t gigaam-v3-ctc-ru-int8.ewm fleurs-ru_ru-tg 1 1
run multi-en-1t gigaam-multilingual-ctc-int8.ewm fleurs-en_us 1 1
run v3-ru-3t gigaam-v3-ctc-ru-int8.ewm fleurs-ru_ru 3 3
# one 10 s clip cold-ish start and its RSS
c=$(ls fleurs-ru_ru/wav/*.wav | head -1)
GOMAXPROCS=1 /usr/bin/time -f "%e s wall, %M KB maxrss" ./earworm transcribe -model gigaam-v3-ctc-ru-int8.ewm $c > /dev/null 2> log-one.txt; echo "== one clip"; cat log-one.txt
grep -E "Rss|Pss|Private_Dirty" /dev/null
