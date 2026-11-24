#!/bin/bash
# The rest of the VPS earworm runs (card 11): Opus ru, English multilingual, all cores, one clip.
# Run inside tmux:  tmux new -s earworm 'bash <this file>'
set -u
S=/tmp/claude-1013/-home-hermes/a0e27e2e-9946-408a-a5f5-0ae4ff5c2cdb/scratchpad
E=$S/repos/earworm; W=$S/stt; cd $W
mkdir -p fleurs-ru_ru-tg/wav; cp fleurs-ru_ru/refs.tsv fleurs-ru_ru-tg/
for f in fleurs-ru_ru/wav/*.wav; do b=$(basename $f .wav); [ -f fleurs-ru_ru-tg/wav/$b.wav ] && continue
  ffmpeg -loglevel error -y -i $f -ac 1 -ar 48000 -c:a libopus -b:a 24k /tmp/ew-$$.ogg && ffmpeg -loglevel error -y -i /tmp/ew-$$.ogg -ac 1 -ar 16000 fleurs-ru_ru-tg/wav/$b.wav; done; rm -f /tmp/ew-$$.ogg
run() { tag=$1 model=$2 set=$3 procs=$4 jobs=$5
  GOMAXPROCS=$procs /usr/bin/time -f "%e s wall, %M KB maxrss" ./earworm transcribe -model $model -j $jobs $set/wav/*.wav > hyp-$tag.raw 2> log-$tag.txt
  sed 's|^.*/||' hyp-$tag.raw > hyp-$tag.tsv
  { echo "== $tag"; tail -2 log-$tag.txt; python3 -I $E/tools/wer/wer.py --refs $set/refs.tsv --hyps hyp-$tag.tsv; } | tee -a rest-summary.txt; }
run v3-ru-tg-1t gigaam-v3-ctc-ru-int8.ewm fleurs-ru_ru-tg 1 1
run multi-en-1t gigaam-multilingual-ctc-int8.ewm fleurs-en_us 1 1
run v3-ru-3t gigaam-v3-ctc-ru-int8.ewm fleurs-ru_ru 3 3
c=$(ls fleurs-ru_ru/wav/*.wav | head -1)
{ echo "== one clip"; GOMAXPROCS=1 /usr/bin/time -f "%e s wall, %M KB maxrss" ./earworm transcribe -model gigaam-v3-ctc-ru-int8.ewm $c 2>&1 >/dev/null; } | tee -a rest-summary.txt
echo "DONE $(date -u +%FT%TZ)" | tee -a rest-summary.txt
