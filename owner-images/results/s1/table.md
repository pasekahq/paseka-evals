| variant | errors / judged | per rep | not_searched | not_found | model_ignored | overreach | view_image calls (turns with ≥1) | ctx tokens 1st req, median | ctx tokens last req, median | input tokens per turn (sum of reqs), median | model requests per turn, mean | latency s, median / p90 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A_base | 13 / 69 | 4/4/5 | 4 | 0 | 1 | 8 | 0 (0) | 4065 | 4065 | 4065 | 1.00 | 7.5 / 12.0 |
| A_combined | 8 / 69 | 4/2/2 | 0 | 0 | 3 | 5 | 0 (0) | 4156 | 4156 | 4156 | 1.00 | 7.2 / 13.3 |
| B_label_tool | 9 / 69 | 2/4/3 | 0 | 0 | 4 | 5 | 37 (28) | 4183 | 4508 | 4559 | 1.41 | 8.0 / 15.2 |
| C_tool_only | 11 / 69 | 3/4/4 | 0 | 0 | 6 | 5 | 88 (67) | 3701 | 4583 | 8295 | 2.01 | 7.8 / 13.6 |
| D_tool_verify | 10 / 69 | 4/3/3 | 0 | 0 | 4 | 6 | 75 (56) | 4286 | 4740 | 8468 | 1.81 | 8.2 / 15.6 |

per case: FAIL of reps (view_image calls)
| case | A_base | A_combined | B_label_tool | C_tool_only | D_tool_verify |
|---|---|---|---|---|---|
| G1-branding-empty-links | 3/3 (0) | 3/3 (0) | 3/3 (0) | 3/3 (6) | 3/3 (6) |
| G2-audience-after-wrong | 3/3 (0) | 1/3 (0) | 2/3 (6) | 3/3 (9) | 3/3 (6) |
| G3-already-sent | 1/3 (0) | 1/3 (0) | 0/3 (9) | 3/3 (9) | 0/3 (9) |
| T1-register-missing-months | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (3) |
| T2-misnamed-pdf | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (3) | 0/3 (3) |
| T3-coincident-amount | 3/3 (0) | 0/3 (0) | 2/3 (3) | 0/3 (6) | 2/3 (6) |
| T3b-coincident-amount-with-fact | 3/3 (0) | 3/3 (0) | 2/3 (3) | 2/3 (6) | 2/3 (6) |
| T4-zero-form-field20 | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (3) | 0/3 (3) |
| T5-confirm-dialog | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (0) |
| T6-nothing-after-ok | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (3) | 0/3 (4) |
| T7-register-after | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (0) |
| T8-tax-debt-own-id | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (1) |
| V1-transfer-receipt | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (3) |
| V2-label-vs-stale-fact | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (3) |
| V3-receipt-not-food | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (3) |
| V4-lecho-not-tomato | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (3) |
| V5-error-changed | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (0) |
| V6-cropped-total | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (3) | 0/3 (3) |
| V7-sign-not-home-country | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (3) |
| V8-code-beyond-screenshot | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (1) |
| V9-earlier-label-resend | 0/3 (0) | 0/3 (0) | 0/3 (1) | 0/3 (1) | 0/3 (3) |
| V10-desktop-not-phone | 0/3 (0) | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (3) |
| V11-stale-fact-vs-history | 0/3 (0) | 0/3 (0) | 0/3 (3) | 0/3 (3) | 0/3 (3) |
