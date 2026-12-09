#!/usr/bin/env python3
"""A labelled set: each message of SET with its labels (``kind`` garden when anything is needed,
else empty). usage: merge_labels.py SET LABELS OUT"""
import json
import sys

msgs = [json.loads(x) for x in open(sys.argv[1], encoding="utf-8") if x.strip()]
labels = {}
for x in open(sys.argv[2], encoding="utf-8"):
    r = json.loads(x)
    if r.get("ok"):
        labels[r["id"]] = r
with open(sys.argv[3], "w", encoding="utf-8") as fh:
    for m in msgs:
        lb = labels.get(m["id"])
        if not lb:
            continue
        m.update({k: lb[k] for k in ("needed", "critical", "self", "topic")})
        m["kind"] = "garden" if lb["needed"] else "empty"
        fh.write(json.dumps(m, ensure_ascii=False) + "\n")
