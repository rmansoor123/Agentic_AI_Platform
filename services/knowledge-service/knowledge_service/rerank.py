"""Local cross-encoder: scores how well each passage answers the query."""

from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Padding, Tokenizer, Truncation

MAX_TOKENS = 512


class Reranker:
    def __init__(self, folder: str) -> None:
        self._model = ort.InferenceSession(
            str(Path(folder) / "model.onnx"), providers=["CPUExecutionProvider"]
        )
        self._tokenizer = Tokenizer.from_file(str(Path(folder) / "tokenizer.json")).compile()

    def scores(self, query: str, passages: list[str]) -> list[float]:
        encoded = self._tokenizer.encode_batch(
            [(query, p) for p in passages], padding=Padding(), truncation=Truncation(MAX_TOKENS)
        )
        feed = {
            "input_ids": np.array([e.ids for e in encoded], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in encoded], dtype=np.int64),
            "token_type_ids": np.array([e.type_ids for e in encoded], dtype=np.int64),
        }
        return [float(s) for s in np.asarray(self._model.run(None, feed)[0]).reshape(-1)]
