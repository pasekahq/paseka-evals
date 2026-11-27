### fact-adding phase (50 proposes per minute + night), per repetition
| run | rep | facts added | proposes | dAnon kB | dRSS kB | anon B/fact | RSS B/fact |
|---|---|---|---|---|---|---|---|
| base-1 | p50r1 | 200 | 200 | 532 | 532 | 2724 | 2724 |
| base-1 | p50r2 | 194 | 200 | 660 | 660 | 3484 | 3484 |
| base-2 | p50r1 | 200 | 200 | 536 | 536 | 2744 | 2744 |
| base-2 | p50r2 | 194 | 200 | 628 | 628 | 3315 | 3315 |
| fix-1 | p50r1 | 200 | 200 | 212 | 212 | 1085 | 1085 |
| fix-1 | p50r2 | 194 | 200 | 288 | 288 | 1520 | 1520 |
| fix-2 | p50r1 | 200 | 200 | 208 | 208 | 1065 | 1065 |
| fix-2 | p50r2 | 194 | 200 | 284 | 284 | 1499 | 1499 |

| build | n | anon B/fact mean | min-max | sd | RSS B/fact mean | min-max | sd |
|---|---|---|---|---|---|---|---|
| base | 4 | 3067 | 2724-3484 | 390 | 3067 | 2724-3484 | 390 |
| fix | 4 | 1292 | 1065-1520 | 251 | 1292 | 1065-1520 | 251 |

### startup on the pre-filled store (3 restarts per run; 20 s after ready / 30 s after the first query)
| run | facts | continuous after fill: RSS / anon kB | restart: before 1st query RSS / anon | after 1st query RSS / anon / HWM kB |
|---|---|---|---|---|
| base-1 restart1 | 2991 | 13604 / 10944 | 13368 / 10772 | 13624 / 10964 / 13696 |
| base-1 restart2 | 2991 | 13604 / 10944 | 13368 / 10772 | 13624 / 10964 / 13696 |
| base-1 restart3 | 2991 | 13604 / 10944 | 13368 / 10772 | 13620 / 10960 / 13696 |
| base-2 restart1 | 2991 | 13516 / 10896 | 13340 / 10776 | 13592 / 10964 / 13696 |
| base-2 restart2 | 2991 | 13516 / 10896 | 13336 / 10772 | 13592 / 10964 / 13696 |
| base-2 restart3 | 2991 | 13516 / 10896 | 13340 / 10776 | 13592 / 10964 / 13696 |
| fix-1 restart1 | 2991 | 8692 / 6072 | 8544 / 5980 | 8796 / 6168 / 8960 |
| fix-1 restart2 | 2991 | 8692 / 6072 | 8540 / 5976 | 8796 / 6168 / 8832 |
| fix-1 restart3 | 2991 | 8692 / 6072 | 8536 / 5972 | 8792 / 6164 / 8832 |
| fix-2 restart1 | 2991 | 8696 / 6068 | 8540 / 5976 | 8796 / 6168 / 8832 |
| fix-2 restart2 | 2991 | 8696 / 6068 | 8540 / 5976 | 8792 / 6164 / 8832 |
| fix-2 restart3 | 2991 | 8696 / 6068 | 8540 / 5976 | 8796 / 6168 / 8832 |

- base: after-query RSS kB mean 13607 (min 13592 max 13624), anon mean 10963, HWM mean 13696; before-query RSS mean 13353
- fix: after-query RSS kB mean 8795 (min 8792 max 8796), anon mean 6167, HWM mean 8853; before-query RSS mean 8540

### search latency (300 queries, k=10, one every 0.2 s)
| run | set | n | errors | lexical_only | p50 ms | p95 ms | p99 ms |
|---|---|---|---|---|---|---|---|
| base-1 | qA | 300 | 0 | 0 | 38.9 | 65.5 | 232.3 |
| base-1 | qB | 300 | 0 | 0 | 41.3 | 69.3 | 239.5 |
| base-2 | qA | 300 | 0 | 0 | 39.5 | 64.7 | 244.8 |
| base-2 | qB | 300 | 0 | 0 | 40.7 | 74.6 | 227.3 |
| fix-1 | qA | 300 | 0 | 0 | 40.4 | 67.9 | 237.5 |
| fix-1 | qB | 300 | 0 | 0 | 40.5 | 77.7 | 231.6 |
| fix-2 | qA | 300 | 0 | 0 | 41.4 | 74.2 | 260.0 |
| fix-2 | qB | 300 | 0 | 0 | 41.2 | 68.1 | 238.8 |

### identical results
- qA: base-1 vs base-2: 300/300 queries with identical ordered top-10 ids
- qA: base-1 vs fix-1: 300/300 queries with identical ordered top-10 ids
- qA: base-1 vs fix-2: 300/300 queries with identical ordered top-10 ids
- qB: base-1 vs base-2: 300/300 queries with identical ordered top-10 ids
- qB: base-1 vs fix-1: 300/300 queries with identical ordered top-10 ids
- qB: base-1 vs fix-2: 300/300 queries with identical ordered top-10 ids
