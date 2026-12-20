"""Client of `paseka-garden-embed` over its pipe (crates/garden/src/embed/pipe.rs): one JSON
request line, an answer header line and n x d little-endian f32."""
from __future__ import annotations

import json
import subprocess

import numpy as np


class Helper:
    def __init__(self, binary: str, model_dir: str, taskset: str | None = None):
        argv = [binary, "--model-dir", model_dir]
        if taskset:
            argv = ["taskset", "-c", taskset] + argv
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.identity = json.loads(self.p.stdout.readline())
        if "error" in self.identity:
            raise RuntimeError(self.identity)

    def _call(self, kind: str, texts: list[str]) -> np.ndarray:
        self.p.stdin.write((json.dumps({"kind": kind, "texts": texts}, ensure_ascii=False) + "\n").encode())
        self.p.stdin.flush()
        head = json.loads(self.p.stdout.readline())
        if "error" in head:
            raise RuntimeError(head["error"])
        n, d = head["count"], head["dim"]
        buf = self.p.stdout.read(4 * n * d)
        return np.frombuffer(buf, dtype="<f4").reshape(n, d)

    def queries(self, texts: list[str]) -> np.ndarray:
        return self._call("query", texts)

    def passages(self, texts: list[str], batch: int = 32) -> np.ndarray:
        out = [self._call("passage", texts[i:i + batch]) for i in range(0, len(texts), batch)]
        return np.vstack(out) if out else np.zeros((0, 384), "f4")

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=30)
