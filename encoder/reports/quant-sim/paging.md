Generic frequency sample (order 'freqW'): MIRACL ru+en docs-3 prefixes, 41183 passages, 17.8 MB, 3627672 tokens, 37255 distinct ids.

#### Whole corpus, checkpoint row order

| corpus | texts | MB text | tokens | distinct ids | R=384: pages / MiB (of 23441 / 91.6) | R=1024: pages / MiB (of 62510 / 244.2) |
|---|---|---|---|---|---|---|
| synth (288 passages + 376 queries) | 664 | 0.2 | 45401 | 6575 | 5161 / 20.2 | 5858 / 22.9 |
| synth + 1k filler | 1664 | 0.6 | 110908 | 6657 | 5227 / 20.4 | 5930 / 23.2 |
| synth + 10k filler | 10664 | 3.7 | 703502 | 6659 | 5228 / 20.4 | 5931 / 23.2 |
| synth + 100k filler | 100664 | 35.1 | 6602506 | 6659 | 5228 / 20.4 | 5931 / 23.2 |
| MIRACL ru+en wiki sample | 23103 | 15.9 | 2956186 | 41549 | 17897 / 69.9 | 29518 / 115.3 |
| all above (synth+100k+wiki) | 123767 | 51.0 | 9558692 | 41898 | 17961 / 70.2 | 29696 / 116.0 |

#### Held-out half B: MiB touched by row order (freqA = order from half A of the same corpus; freqW = order from the generic sample); floor = distinct_B × R packed

| corpus | distinct B | B ids unseen in A (occ. share) | R | orig | freqA | freqW | floor |
|---|---|---|---|---|---|---|---|
| synth (288 passages + 376 queries) | 4692 | 1890 (11.58 %) | 384 | 14.9 | 9.0 | 9.3 | 1.7 |
| synth (288 passages + 376 queries) | 4692 | 1890 (11.58 %) | 1024 | 16.5 | 11.5 | 13.3 | 4.6 |
| synth + 1k filler | 4828 | 1927 (4.92 %) | 384 | 15.3 | 9.2 | 9.5 | 1.8 |
| synth + 1k filler | 4828 | 1927 (4.92 %) | 1024 | 17.0 | 11.7 | 13.6 | 4.7 |
| synth + 10k filler | 4683 | 1737 (0.68 %) | 384 | 14.9 | 8.6 | 9.4 | 1.7 |
| synth + 10k filler | 4683 | 1737 (0.68 %) | 1024 | 16.5 | 11.1 | 13.3 | 4.6 |
| synth + 100k filler | 4949 | 1941 (0.08 %) | 384 | 15.6 | 9.1 | 9.6 | 1.8 |
| synth + 100k filler | 4949 | 1941 (0.08 %) | 1024 | 17.4 | 11.7 | 13.9 | 4.8 |
| MIRACL ru+en wiki sample | 36757 | 4784 (0.54 %) | 384 | 66.6 | 30.7 | 32.7 | 13.5 |
| MIRACL ru+en wiki sample | 36757 | 4784 (0.54 %) | 1024 | 105.5 | 53.5 | 56.4 | 35.9 |
| all above (synth+100k+wiki) | 36931 | 4675 (0.16 %) | 384 | 66.9 | 30.4 | 32.9 | 13.5 |
| all above (synth+100k+wiki) | 36931 | 4675 (0.16 %) | 1024 | 105.9 | 53.4 | 56.7 | 36.1 |

#### Half B cumulative: MiB of the most-used pages that cover 90 / 99 / 99.9 % of token occurrences

| corpus | R | orig | freqA | freqW |
|---|---|---|---|---|
| synth (288 passages + 376 queries) | 384 | 6.5 / 13.4 / 14.2 | 1.9 / 7.7 / 8.5 | 3.5 / 8.1 / 8.9 |
| synth (288 passages + 376 queries) | 1024 | 8.0 / 15.6 / 16.4 | 4.1 / 10.6 / 11.4 | 6.1 / 12.4 / 13.2 |
| synth + 1k filler | 384 | 2.9 / 12.5 / 14.4 | 0.6 / 6.6 / 8.6 | 1.9 / 7.1 / 9.0 |
| synth + 1k filler | 1024 | 3.7 / 14.8 / 16.8 | 1.4 / 9.5 / 11.5 | 2.9 / 11.4 / 13.4 |
| synth + 10k filler | 384 | 0.9 / 4.6 / 12.9 | 0.1 / 1.0 / 6.8 | 0.8 / 2.8 / 7.7 |
| synth + 10k filler | 1024 | 1.0 / 5.8 / 15.1 | 0.3 / 2.4 / 9.7 | 1.0 / 4.4 / 11.9 |
| synth + 100k filler | 384 | 0.9 / 1.4 / 5.3 | 0.1 / 0.2 / 1.2 | 0.8 / 1.3 / 3.1 |
| synth + 100k filler | 1024 | 0.9 / 1.5 / 6.9 | 0.2 / 0.4 / 2.9 | 0.9 / 1.4 / 5.1 |
| MIRACL ru+en wiki sample | 384 | 19.0 / 46.2 / 59.7 | 3.8 / 11.1 / 24.0 | 5.0 / 13.0 / 26.0 |
| MIRACL ru+en wiki sample | 1024 | 28.7 / 74.1 / 99.7 | 10.1 / 28.9 / 47.7 | 12.4 / 32.1 / 50.6 |
| all above (synth+100k+wiki) | 384 | 4.5 / 34.5 / 54.6 | 0.9 / 7.5 / 16.3 | 1.8 / 9.2 / 19.1 |
| all above (synth+100k+wiki) | 1024 | 6.7 / 53.8 / 89.6 | 2.3 / 19.7 / 38.4 | 3.5 / 22.9 / 41.8 |
