"""Torch-free text encoders on ONNX Runtime.

- Bi-encoder: BAAI/bge-small-en-v1.5 (CLS pooling, L2-normalised), 384 dimensions
- Cross-encoder: cross-encoder/ms-marco-MiniLM-L-6-v2 (relevance logit)

Model files are fetched from the Hugging Face Hub once and cached under data/models.
"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import onnxruntime as ort
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

MODELS = Path(__file__).resolve().parents[1] / "data" / "models"
EMBED_REPO = os.getenv("EMBED_MODEL", "BAAI/bge-small-en-v1.5")
RERANK_REPO = os.getenv("RERANK_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2")


def _fetch(repo: str) -> tuple[Path, Path]:
    local = MODELS / repo.replace("/", "__")
    onnx = hf_hub_download(repo, "onnx/model.onnx", local_dir=local)
    tok = hf_hub_download(repo, "tokenizer.json", local_dir=local)
    return Path(onnx), Path(tok)


def _session(path: Path) -> ort.InferenceSession:
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = max(1, (os.cpu_count() or 2) // 2)
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])


class _Base:
    max_len = 512

    def __init__(self, repo: str):
        onnx, tok = _fetch(repo)
        self.tok = Tokenizer.from_file(str(tok))
        self.tok.enable_truncation(self.max_len)
        self.tok.enable_padding(pad_id=0, pad_token="[PAD]")
        self.sess = _session(onnx)
        self.inputs = {i.name for i in self.sess.get_inputs()}

    def _feed(self, encs) -> dict:
        ids = np.array([e.ids for e in encs], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encs], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.array([e.type_ids for e in encs], dtype=np.int64)
        return feed


class BiEncoder(_Base):
    def __init__(self, repo: str = EMBED_REPO):
        super().__init__(repo)

    def encode(self, texts: list[str], batch_size: int = 32, normalize: bool = True, progress: bool = False) -> np.ndarray:
        out = []
        for start in range(0, len(texts), batch_size):
            encs = self.tok.encode_batch(texts[start : start + batch_size])
            hidden = self.sess.run(None, self._feed(encs))[0]  # (b, seq, dim)
            vec = hidden[:, 0, :]  # CLS pooling, as bge specifies
            if normalize:
                vec = vec / np.linalg.norm(vec, axis=1, keepdims=True).clip(min=1e-12)
            out.append(vec.astype(np.float32))
            if progress and (start // batch_size) % 20 == 0:
                print(f"  embedded {start + len(encs)}/{len(texts)}", flush=True)
        return np.vstack(out) if out else np.zeros((0, 384), dtype=np.float32)


class CrossEncoder(_Base):
    max_len = 320

    def __init__(self, repo: str = RERANK_REPO):
        super().__init__(repo)

    def predict(self, pairs: list[tuple[str, str]], batch_size: int = 16) -> np.ndarray:
        scores = []
        for start in range(0, len(pairs), batch_size):
            batch = pairs[start : start + batch_size]
            encs = self.tok.encode_batch([(q, d) for q, d in batch])
            logits = self.sess.run(None, self._feed(encs))[0]
            scores.extend(logits.reshape(-1).tolist())
        return np.asarray(scores, dtype=np.float32)
