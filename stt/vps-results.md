# Speech to text on the pilot VPS (2026-11-24)

Host: 3 vCPU Intel Xeon (Skylake), AVX2, AVX-512F/BW, no VNNI. `golang.org/x/sys/cpu` reports
HasAVX2 = true, so earworm runs its AVX2 kernel (`matMulTI8Block4`). The ummanu stack was stopped.

| Engine | Set | Threads | WER | RTF | Peak RSS |
|---|---|---|---|---|---|
| earworm GigaAM v3 ru int8 (commit 3c0ee77) | FLEURS ru_ru test, first 200 (37.7 min) | 1 | 7.86 % (298 / 3791) | 0.86 (1949 s) | 292 MB |
| same, Apple M3 Pro (from mac-results.md) | same | 1 | 7.86 % | 0.34 | 243-305 MB |

Same hypotheses as on the Mac (bit-equal kernels); 2.5 times slower on one Skylake vCPU.

Still to run (`vps-earworm-run-rest.sh`, inside tmux): Opus 24 kbit/s ru, multilingual on FLEURS
en, all three cores, one clip's start and RSS.
