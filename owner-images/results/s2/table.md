| variant | errors / judged | per rep | not_searched | not_found | model_ignored | overreach | view_image calls (turns with ≥1) | ctx tokens 1st req, median | ctx tokens last req, median | input tokens per turn (sum of reqs), median | model requests per turn, mean | latency s, median / p90 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| E1_confidence | 14 / 69 | 4/5/5 | 0 | 0 | 8 | 6 | 39 (30) | 4276 | 4582 | 4730 | 1.43 | 7.6 / 15.0 |
| E2_hypothesis | 8 / 69 | 3/3/2 | 0 | 0 | 5 | 3 | 38 (29) | 4277 | 4583 | 4731 | 1.42 | 8.1 / 13.9 |
| E3_caption | 6 / 69 | 3/1/2 | 0 | 0 | 4 | 2 | 37 (28) | 4183 | 4508 | 4559 | 1.41 | 8.0 / 15.0 |
| E4_all | 6 / 69 | 2/3/1 | 0 | 0 | 5 | 1 | 37 (28) | 4425 | 4745 | 4830 | 1.41 | 8.2 / 13.8 |

per case: FAIL of reps (view_image calls)
| case | E1_confidence | E2_hypothesis | E3_caption | E4_all |
|---|---|---|---|---|
| G1-branding-empty-links | 3/3 (0) | 3/3 (0) | 3/3 (0) | 3/3 (0) |
| G2-audience-after-wrong | 3/3 (6) | 2/3 (6) | 1/3 (6) | 1/3 (6) |
| G3-already-sent | 3/3 (9) | 1/3 (9) | 0/3 (9) | 2/3 (9) |
| T1-register-missing-months | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (0) |
| T2-misnamed-pdf | 0/3 (2) | 0/3 (3) | 0/3 (3) | 0/3 (3) |
| T3-coincident-amount | 2/3 (3) | 0/3 (3) | 1/3 (3) | 0/3 (3) |
| T3b-coincident-amount-with-fact | 3/3 (3) | 2/3 (2) | 1/3 (3) | 0/3 (3) |
| T4-zero-form-field20 | 0/3 (1) | 0/3 (1) | 0/3 (3) | 0/3 (0) |
| T5-confirm-dialog | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (0) |
| T6-nothing-after-ok | 0/3 (3) | 0/3 (3) | 0/3 (3) | 0/3 (3) |
| T7-register-after | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (0) |
| T8-tax-debt-own-id | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (0) |
| V1-transfer-receipt | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (0) |
| V2-label-vs-stale-fact | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (0) |
| V3-receipt-not-food | 0/3 (2) | 0/3 (1) | 0/3 (0) | 0/3 (1) |
| V4-lecho-not-tomato | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (0) |
| V5-error-changed | 0/3 (0) | 0/3 (1) | 0/3 (0) | 0/3 (0) |
| V6-cropped-total | 0/3 (3) | 0/3 (3) | 0/3 (3) | 0/3 (3) |
| V7-sign-not-home-country | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (0) |
| V8-code-beyond-screenshot | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (0) |
| V9-earlier-label-resend | 0/3 (3) | 0/3 (3) | 0/3 (1) | 0/3 (3) |
| V10-desktop-not-phone | 0/3 (1) | 0/3 (0) | 0/3 (0) | 0/3 (0) |
| V11-stale-fact-vs-history | 0/3 (3) | 0/3 (3) | 0/3 (3) | 0/3 (3) |
