"""Text to vectors on this machine, so search and memory need no provider (ADR-0029).

all-MiniLM-L6-v2, baked into the image. model-gateway serves it; scripts/migrate.py uses it to renew stored vectors.
"""

import json
from functools import cache
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Padding, Tokenizer, Truncation

from common.config import env

ort.disable_telemetry_events()  # nothing about this platform goes to the makers of the library

MODEL, SIZE = "all-minilm-l6-v2", 384
MAX_TOKENS, BATCH = 256, 32  # the model was made for texts of up to 256 tokens; the rest is not read


class Embedder:
    def __init__(self, folder: str) -> None:
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self._model = ort.InferenceSession(
            str(Path(folder) / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self._tokenizer = Tokenizer.from_file(str(Path(folder) / "tokenizer.json")).compile()

    def vectors(self, texts: list[str]) -> tuple[list[list[float]], int]:
        """One vector of length 1 per text, and how many tokens were read."""
        out: list[list[float]] = []
        read = 0
        for start in range(0, len(texts), BATCH):
            encoded = self._tokenizer.encode_batch(
                texts[start : start + BATCH], padding=Padding(), truncation=Truncation(MAX_TOKENS)
            )
            mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
            feed = {
                "input_ids": np.array([e.ids for e in encoded], dtype=np.int64),
                "attention_mask": mask,
                "token_type_ids": np.array([e.type_ids for e in encoded], dtype=np.int64),
            }
            states = np.asarray(self._model.run(None, feed)[0])
            weights = mask[:, :, None]
            mean = (states * weights).sum(axis=1) / weights.sum(axis=1)
            mean /= np.maximum(np.linalg.norm(mean, axis=1, keepdims=True), 1e-12)
            out += [[round(float(x), 7) for x in row] for row in mean]
            read += int(mask.sum())
        return out, read


@cache
def embedder() -> Embedder:
    return Embedder(env("EMBEDDING_DIR"))


def as_vector(values: list[float]) -> str:
    """The text form pgvector reads."""
    return json.dumps(values)
