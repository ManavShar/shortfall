"""Hybrid retrieval: BM25 + dense embeddings fused with reciprocal rank fusion,
then re-ranked by a cross-encoder. Everything runs on CPU."""
from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from rank_bm25 import BM25Okapi

INDEX_DIR = Path(__file__).resolve().parents[1] / "data" / "index"
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

_TOKEN = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
_STOP = set(
    "a an and are as at be by for from has have in is it its of on or that the this to was were will with which may should not no can".split()
)


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


@dataclass
class Hit:
    id: str
    text: str
    title: str
    source: str
    url: str
    drug: str
    section: str
    score: float
    meta: dict

    def cite(self) -> str:
        return f"[{self.id}]"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "text": self.text,
            "title": self.title,
            "source": self.source,
            "url": self.url,
            "drug": self.drug,
            "section": self.section,
            "score": round(float(self.score), 4),
            "meta": self.meta,
        }


class KnowledgeIndex:
    def __init__(self, index_dir: Path = INDEX_DIR, use_reranker: bool | None = None):
        self.dir = index_dir
        self.chunks: list[dict] = [json.loads(l) for l in (index_dir / "chunks.jsonl").read_text(encoding="utf-8").splitlines()]
        self.by_id = {c["id"]: c for c in self.chunks}
        self.emb = np.load(index_dir / "embeddings.npy")
        self.bm25 = BM25Okapi([tokenize(c["title"] + " " + c["text"]) for c in self.chunks])
        self._embedder = None
        self._reranker = None
        # The MS MARCO cross-encoder did not improve ranking on clinical text (eval/retrieval_check.py)
        # and adds about a second per search, so it is off unless USE_RERANKER=1.
        self.use_reranker = use_reranker if use_reranker is not None else os.getenv("USE_RERANKER", "0") == "1"
        self.rerank_pool = 16
        self._lock = threading.Lock()

    # Models are loaded lazily so the API starts quickly.
    @property
    def embedder(self):
        if self._embedder is None:
            from app.rag.encoders import BiEncoder

            self._embedder = BiEncoder()
        return self._embedder

    @property
    def reranker(self):
        if self._reranker is None:
            from app.rag.encoders import CrossEncoder

            self._reranker = CrossEncoder()
        return self._reranker

    def _mask(self, drug: str | None, sources: list[str] | None, sections: list[str] | None) -> np.ndarray:
        mask = np.ones(len(self.chunks), dtype=bool)
        if drug:
            d = drug.lower().split(",")[0].strip()
            mask &= np.array([d in c["drug"] or (c["source"] not in ("fda_label", "fda_shortage")) and d in c["text"].lower() for c in self.chunks])
        if sources:
            mask &= np.array([c["source"] in sources for c in self.chunks])
        if sections:
            mask &= np.array([c["section"] in sections for c in self.chunks])
        return mask

    def search(
        self,
        query: str,
        k: int = 6,
        drug: str | None = None,
        sources: list[str] | None = None,
        sections: list[str] | None = None,
        pool: int = 30,
    ) -> list[Hit]:
        with self._lock:
            mask = self._mask(drug, sources, sections)
            if not mask.any():
                return []
            idx = np.flatnonzero(mask)

            bm = self.bm25.get_scores(tokenize(query))[idx]
            qv = self.embedder.encode([QUERY_PREFIX + query])[0]
            dense = self.emb[idx] @ qv

            # Weighted reciprocal rank fusion: dense carries most of the weight; BM25 breaks ties on
            # exact terms (drug names, section words, policy numbers). Weight chosen with retrieval_check.py.
            rrf: dict[int, float] = {}
            for weight, ranking in ((0.15, np.argsort(-bm)[:pool]), (1.0, np.argsort(-dense)[:pool])):
                for rank, j in enumerate(ranking):
                    rrf[int(idx[j])] = rrf.get(int(idx[j]), 0.0) + weight / (60 + rank)
            cand = sorted(rrf, key=rrf.get, reverse=True)[: self.rerank_pool]

            if self.use_reranker and cand:
                pairs = [(query, self.chunks[i]["title"] + ". " + self.chunks[i]["text"]) for i in cand]
                scores = self.reranker.predict(pairs)
                order = np.argsort(-np.asarray(scores))
                ranked = [(cand[o], float(scores[o])) for o in order]
            else:
                ranked = [(i, rrf[i]) for i in cand]

        hits = []
        for i, s in ranked[:k]:
            c = self.chunks[i]
            hits.append(Hit(c["id"], c["text"], c["title"], c["source"], c["url"], c["drug"], c["section"], s, c.get("meta", {})))
        return hits

    def get(self, chunk_id: str) -> dict | None:
        return self.by_id.get(chunk_id)


_INDEX: KnowledgeIndex | None = None


def get_index() -> KnowledgeIndex:
    global _INDEX
    if _INDEX is None:
        _INDEX = KnowledgeIndex()
    return _INDEX
