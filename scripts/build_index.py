"""Chunk the corpus and embed it. Writes backend/app/data/index/{chunks.jsonl, embeddings.npy}.

Usage:  python scripts/build_index.py
"""
from __future__ import annotations

import json
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.rag.chunking import build_all  # noqa: E402
from app.rag.index import INDEX_DIR  # noqa: E402


def main() -> None:
    t0 = time.time()
    chunks = build_all()
    print(f"{len(chunks)} chunks", dict(Counter(c.source for c in chunks)))
    INDEX_DIR.mkdir(parents=True, exist_ok=True)
    with open(INDEX_DIR / "chunks.jsonl", "w", encoding="utf-8") as fh:
        for c in chunks:
            fh.write(json.dumps(c.to_dict()) + "\n")

    from app.rag.encoders import BiEncoder

    model = BiEncoder()
    texts = [f"{c.title}. {c.text}" for c in chunks]
    emb = model.encode(texts, batch_size=32, progress=True)
    np.save(INDEX_DIR / "embeddings.npy", emb.astype(np.float32))
    print(f"done in {time.time() - t0:.0f}s, shape {emb.shape}")


if __name__ == "__main__":
    main()
