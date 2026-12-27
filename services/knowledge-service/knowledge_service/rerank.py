"""Local cross-encoder: scores how well each passage answers the query."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Padding, Tokenizer, Truncation

ort.disable_telemetry_events()  # nothing about this platform goes to the makers of the library

MAX_TOKENS, PART = 512, 8


class Reranker:
    def __init__(self, folder: str) -> None:
        options = (
            ort.SessionOptions()
        )  # by default one search takes every core, and 50 searches fight for them
        options.intra_op_num_threads = 2
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self._model = ort.InferenceSession(
            str(Path(folder) / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self._workers = ThreadPoolExecutor(3)
        self._tokenizer = Tokenizer.from_file(str(Path(folder) / "tokenizer.json")).compile()

    async def scores(self, query: str, passages: list[str]) -> list[float]:
        return await asyncio.get_running_loop().run_in_executor(self._workers, self._scores, query, passages)

    def _scores(self, query: str, passages: list[str]) -> list[float]:
        """In parts of similar length: a short passage beside a long one costs as much as the long one."""
        order = sorted(range(len(passages)), key=lambda i: len(passages[i]))
        out = [0.0] * len(passages)
        for start in range(0, len(order), PART):
            part = order[start : start + PART]
            for i, score in zip(part, self._part(query, [passages[i] for i in part]), strict=True):
                out[i] = score
        return out

    def _part(self, query: str, passages: list[str]) -> list[float]:
        encoded = self._tokenizer.encode_batch(
            [(query, p) for p in passages], padding=Padding(), truncation=Truncation(MAX_TOKENS)
        )
        feed = {
            "input_ids": np.array([e.ids for e in encoded], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in encoded], dtype=np.int64),
            "token_type_ids": np.array([e.type_ids for e in encoded], dtype=np.int64),
        }
        return [float(s) for s in np.asarray(self._model.run(None, feed)[0]).reshape(-1)]
