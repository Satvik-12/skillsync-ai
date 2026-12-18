"""Document/vector store: persisted TF-IDF index (pure python, deterministic, no model download).
Holds JDs, rubrics, module descriptions, PoC briefs/guides and ad-hoc document chunks with provenance metadata.
The interface (add/build/search with metadata filter) mirrors an embedding store so a dense model can be swapped in."""
from __future__ import annotations

import json
import math
import re
from collections import Counter

from . import config as C

STOP = set("a an and are as at be by for from has have in is it its of on or that the this to was were will with we our their they you your not".split())


def tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in STOP and len(t) > 1]


class VectorStore:
    def __init__(self):
        self.docs: dict[str, dict] = {}
        self.idf: dict[str, float] = {}

    def add(self, doc_id: str, text: str, meta: dict) -> None:
        self.docs[doc_id] = {"tf": dict(Counter(tokens(text))), "meta": meta, "len": len(text)}

    def build(self) -> None:
        n = len(self.docs) or 1
        df = Counter()
        for d in self.docs.values():
            df.update(d["tf"].keys())
        self.idf = {t: math.log((1 + n) / (1 + c)) + 1 for t, c in df.items()}
        for d in self.docs.values():
            vec = {t: (1 + math.log(c)) * self.idf[t] for t, c in d["tf"].items()}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            d["vec"] = {t: round(v / norm, 6) for t, v in vec.items()}

    def search(self, query: str, k: int = 3, doc_type: str | None = None, min_score: float = 0.0) -> list[dict]:
        q = Counter(tokens(query))
        qv = {t: (1 + math.log(c)) * self.idf.get(t, 0.0) for t, c in q.items()}
        norm = math.sqrt(sum(v * v for v in qv.values())) or 1.0
        res = []
        for did, d in self.docs.items():
            if doc_type and d["meta"].get("doc_type") != doc_type:
                continue
            s = sum(w / norm * d["vec"].get(t, 0.0) for t, w in qv.items())
            if s >= min_score and s > 0:
                res.append({"doc_id": did, "score": round(s, 4), "meta": d["meta"]})
        res.sort(key=lambda r: (-r["score"], r["doc_id"]))
        return res[:k]

    def save(self) -> None:
        C.VECTOR.parent.mkdir(parents=True, exist_ok=True)
        C.VECTOR.write_text(json.dumps({"idf": self.idf, "docs": self.docs}, sort_keys=True), encoding="utf-8")

    @classmethod
    def load(cls) -> "VectorStore":
        vs = cls()
        if C.VECTOR.exists():
            raw = json.loads(C.VECTOR.read_text(encoding="utf-8"))
            vs.idf, vs.docs = raw["idf"], raw["docs"]
        return vs
