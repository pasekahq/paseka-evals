"""Read-only view of a frozen garden snapshot (garden.sqlite3): current facts with their e5
vectors, entities, seedbed records. Used for the dense side outside the daemon (seedbed parity),
entity cards and the label pools."""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass



@dataclass
class Fact:
    fact_id: str
    seq: int
    entity: str
    text: str
    recorded_at: int
    observed_at: int
    source_ref: str
    sensitivity: str
    trust: float


class Snapshot:
    def __init__(self, path: str, now: float | None = None):
        self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        self.now = int(now or time.time())
        self.facts: dict[str, Fact] = {}
        q = ("SELECT seq, id, entity, text, recorded_at, observed_at, source_ref, sensitivity, trust_score "
             "FROM facts WHERE superseded_at IS NULL AND valid_from <= ?1 AND (valid_to IS NULL OR ?1 < valid_to) "
             "AND (expires_at IS NULL OR ?1 < expires_at)")
        for seq, fid, ent, text, rec, obs, src, sens, trust in self.db.execute(q, (self.now,)):
            self.facts[fid] = Fact(fid, seq, ent, text, rec, obs, src, sens, trust)
        self.entities = {}
        for eid, kind, name, norm, merged in self.db.execute(
                "SELECT id, kind, name, name_norm, merged_into FROM entities"):
            self.entities[eid] = {"id": eid, "kind": kind, "name": name, "norm": norm, "merged_into": merged}
        self.by_entity: dict[str, list[str]] = {}
        for f in self.facts.values():
            self.by_entity.setdefault(f.entity, []).append(f.fact_id)

    def matrix(self):
        """Ids and an (n, d) float32 matrix of the current facts' vectors."""
        import numpy as np
        seq2id = {f.seq: f.fact_id for f in self.facts.values()}
        ids, vecs = [], []
        for seq, blob in self.db.execute("SELECT fact, v FROM fact_vectors"):
            fid = seq2id.get(seq)
            if fid is None:
                continue
            ids.append(fid)
            vecs.append(np.frombuffer(blob, dtype="<f4"))
        return ids, np.vstack(vecs)

    def seeds(self):
        """All seedbed records: seq, fact text, entity name, written/processed times, the fact ids
        it became."""
        out = []
        for seq, cand, written, processed, outcome in self.db.execute(
                "SELECT seq, candidate, written_at, processed_at, outcome FROM seedbed"):
            try:
                c = json.loads(cand)
            except ValueError:
                c = {}
            became = []
            try:
                became = [o.get("fact_id") for o in json.loads(outcome or "[]") if o.get("fact_id")]
            except (ValueError, AttributeError):
                pass
            out.append({"seq": seq, "text": c.get("fact") or "", "entity": c.get("entity") or "",
                        "written_at": written, "processed_at": processed, "became": became})
        return out
