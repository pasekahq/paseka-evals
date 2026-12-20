#!/usr/bin/env python3
"""A fake Claude Code CLI for the skill-selection tests: prints the JSON envelope of `claude -p --output-format
json` with a canned answer, and never calls a model.

The request comes on stdin; FAKE_SKILLS_ANSWERS names a JSON file of request to answer (default `none`). An
answer `!fail` exits 1 without an envelope, `!refuse` prints a usage-limit error envelope and exits 1, and
`!flaky:<answer>` fails the first call of its request (marked by a file beside the answers) and answers
`<answer>` after. FAKE_SKILLS_LOG, when set, gets one JSON line per call: the arguments and the working directory.
"""
import hashlib
import json
import os
import sys
from pathlib import Path


def main() -> int:
    request = sys.stdin.read()
    log = os.environ.get("FAKE_SKILLS_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "stdin": request}, ensure_ascii=False)
                    + "\n")
    answers_path = os.environ.get("FAKE_SKILLS_ANSWERS")
    answers = json.loads(Path(answers_path).read_text("utf-8")) if answers_path else {}
    answer = answers.get(request, "none")
    if answer.startswith("!flaky:"):
        mark = Path(answers_path).with_name("flaky-" + hashlib.sha256(request.encode()).hexdigest()[:12])
        if not mark.exists():
            mark.write_text("", "utf-8")
            answer = "!fail"
        else:
            answer = answer[len("!flaky:"):]
    if answer == "!fail":
        print("fake claude: failed", file=sys.stderr)
        return 1
    if answer == "!refuse":
        print(json.dumps({"type": "result", "is_error": True, "result": "Claude AI usage limit reached",
                          "api_error_status": 429}))
        return 1
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": answer,
                      "usage": {"input_tokens": 600, "output_tokens": 4, "cache_read_input_tokens": 0,
                                "cache_creation_input_tokens": 0},
                      "modelUsage": {"claude-fake-1": {}}, "total_cost_usd": 0.001}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
