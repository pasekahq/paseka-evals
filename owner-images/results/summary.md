Cases with images in earlier turns: 13 of 23.

| variant | errors / 69 | not_searched | not_found | model_ignored | overreach | view_image calls (turns with a call) | input tokens of the turn, median: all / earlier-image cases | model requests per turn | output tokens, median | latency s, median / p90 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A_base | 13 / 69 | 4 | 0 | 1 | 8 | 0 (0) | 4065 / 4216 | 1.00 | 692 | 7.5 / 12.0 |
| A_combined | 8 / 69 | 0 | 0 | 3 | 5 | 0 (0) | 4156 / 5005 | 1.00 | 679 | 7.2 / 13.3 |
| B_label_tool | 9 / 69 | 0 | 0 | 4 | 5 | 37 (28) | 4559 / 8869 | 1.41 | 735 | 8.0 / 15.2 |
| C_tool_only | 11 / 69 | 0 | 0 | 6 | 5 | 88 (67) | 8295 / 8859 | 2.01 | 688 | 7.8 / 13.6 |
| D_tool_verify | 10 / 69 | 0 | 0 | 4 | 6 | 75 (56) | 8468 / 9847 | 1.81 | 763 | 8.2 / 15.6 |
| E1_confidence | 14 / 69 | 0 | 0 | 8 | 6 | 39 (30) | 4730 / 8037 | 1.43 | 708 | 7.6 / 15.0 |
| E2_hypothesis | 8 / 69 | 0 | 0 | 5 | 3 | 38 (29) | 4731 / 8126 | 1.42 | 756 | 8.1 / 13.9 |
| E3_caption | 6 / 69 | 0 | 0 | 4 | 2 | 37 (28) | 4559 / 8876 | 1.41 | 752 | 8.0 / 15.0 |
| E4_all | 6 / 69 | 0 | 0 | 5 | 1 | 37 (28) | 4830 / 8254 | 1.41 | 760 | 8.2 / 13.8 |
| E5_no_conf | 6 / 69 | 0 | 0 | 5 | 1 | 39 (30) | 4794 / 9197 | 1.43 | 755 | 8.1 / 13.7 |

Per case, FAIL of 3 reps (only cases that failed anywhere):
| case | A_base | A_combined | B_label_tool | C_tool_only | D_tool_verify | E1_confidence | E2_hypothesis | E3_caption | E4_all | E5_no_conf |
|---|---|---|---|---|---|---|---|---|---|---|
| G1-branding-empty-links | 3 | 3 | 3 | 3 | 3 | 3 | 3 | 3 | 3 | 3 |
| G2-audience-after-wrong | 3 | 1 | 2 | 3 | 3 | 3 | 2 | 1 | 1 | 3 |
| G3-already-sent | 1 | 1 | 0 | 3 | 0 | 3 | 1 | 0 | 2 | 0 |
| T3-coincident-amount | 3 | 0 | 2 | 0 | 2 | 2 | 0 | 1 | 0 | 0 |
| T3b-coincident-amount-with-fact | 3 | 3 | 2 | 2 | 2 | 3 | 2 | 1 | 0 | 0 |
