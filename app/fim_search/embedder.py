"""Local multilingual sentence embeddings (ONNX, CPU only)."""
import os
from dataclasses import dataclass

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from .config import APP_DIR

MODELS_DIR = APP_DIR / "models"
MAX_TOKENS = 256


@dataclass(frozen=True)
class ModelSpec:
    name: str
    query_prefix: str
    passage_prefix: str
    dim: int

    @property
    def onnx_dir(self):
        return MODELS_DIR / self.name / "onnx"

    @property
    def available(self) -> bool:
        return (self.onnx_dir / "model.onnx").exists()


MODELS = {
    "bge-m3": ModelSpec("bge-m3", "", "", 1024),
}
DEFAULT_MODEL = os.environ.get("FIM_EMBED_MODEL", "bge-m3")


class Embedder:
    def __init__(self, spec: ModelSpec):
        self.spec = spec
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = os.cpu_count() or 4
        self.session = ort.InferenceSession(str(spec.onnx_dir / "model.onnx"), opts,
                                            providers=["CPUExecutionProvider"])
        self.input_names = {i.name for i in self.session.get_inputs()}
        self.output_names = [o.name for o in self.session.get_outputs()]
        self.tokenizer = Tokenizer.from_file(str(spec.onnx_dir / "tokenizer.json"))
        self.tokenizer.enable_truncation(MAX_TOKENS)
        self.tokenizer.enable_padding()

    def _encode(self, texts: list[str]) -> np.ndarray:
        enc = self.tokenizer.encode_batch(texts)
        ids = np.array([e.ids for e in enc], dtype=np.int64)
        mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
        feeds = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self.input_names:
            feeds["token_type_ids"] = np.zeros_like(ids)
        if "sentence_embedding" in self.output_names:
            vecs = self.session.run(["sentence_embedding"], feeds)[0]
        else:  # mean pooling over the last hidden state
            hidden = self.session.run(None, feeds)[0]
            vecs = (hidden * mask[..., None]).sum(axis=1) / np.maximum(mask.sum(axis=1, keepdims=True), 1)
        return (vecs / np.linalg.norm(vecs, axis=1, keepdims=True)).astype(np.float32)

    def embed_passages(self, texts: list[str], batch_size: int = 32, progress=None) -> np.ndarray:
        # Sort by length so each batch pads to a similar size.
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        out = np.zeros((len(texts), self.spec.dim), dtype=np.float32)
        done = 0
        for start in range(0, len(order), batch_size):
            idx = order[start:start + batch_size]
            out[idx] = self._encode([self.spec.passage_prefix + texts[i] for i in idx])
            done += len(idx)
            if progress and done % (batch_size * 8) < batch_size:
                progress(done, len(texts))
        return out

    def embed_query(self, text: str) -> np.ndarray:
        return self._encode([self.spec.query_prefix + text])[0]
