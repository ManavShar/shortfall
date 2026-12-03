"""Recall@k check for the hybrid retriever, with ablations (BM25 only, dense only, hybrid, hybrid + rerank).

Usage:  python eval/retrieval_check.py
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.rag.index import QUERY_PREFIX, get_index, tokenize  # noqa: E402

K = 5


def ranked_ids(idx, q, mode):
    mask = idx._mask(q.get("drug"), q.get("sources"), None)
    ids = np.flatnonzero(mask)
    if mode == "bm25":
        s = idx.bm25.get_scores(tokenize(q["query"]))[ids]
        return [idx.chunks[ids[j]]["id"] for j in np.argsort(-s)[:K]]
    if mode == "dense":
        qv = idx.embedder.encode([QUERY_PREFIX + q["query"]])[0]
        s = idx.emb[ids] @ qv
        return [idx.chunks[ids[j]]["id"] for j in np.argsort(-s)[:K]]
    idx.use_reranker = mode == "hybrid+rerank"
    hits = idx.search(q["query"], k=K, drug=q.get("drug"), sources=q.get("sources"))
    return [h.id for h in hits]


def main() -> None:
    queries = yaml.safe_load((ROOT / "eval" / "retrieval_queries.yaml").read_text(encoding="utf-8"))
    idx = get_index()
    results = {}
    for mode in ["bm25", "dense", "hybrid", "hybrid+rerank"]:
        t0, hits, misses, rr = time.time(), 0, [], 0.0
        for q in queries:
            got = ranked_ids(idx, q, mode)
            flags = [any(re.sub(r"^(fda:[a-z-]+?)\d+:", lambda m: m.group(1) + ":", g).startswith(e) for e in q["expect"]) for g in got]
            ok = any(flags)
            rr += 1.0 / (flags.index(True) + 1) if ok else 0.0
            hits += ok
            if not ok:
                misses.append({"query": q["query"], "top": got[:3]})
        results[mode] = {"recall@5": round(hits / len(queries), 3), "mrr@5": round(rr / len(queries), 3), "ms_per_query": int((time.time() - t0) * 1000 / len(queries)), "misses": misses}
        print(f"{mode:15s} recall@{K} = {results[mode]['recall@5']:.2f}  MRR@{K} = {results[mode]['mrr@5']:.3f}  ({results[mode]['ms_per_query']} ms/query)")
    out = ROOT / "eval" / "results"
    out.mkdir(parents=True, exist_ok=True)
    (out / "retrieval.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    for m in results["hybrid+rerank"]["misses"]:
        print("  miss:", m)


if __name__ == "__main__":
    main()
