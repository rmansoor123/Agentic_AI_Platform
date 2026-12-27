"""Local prompt-injection classifier (DeBERTa, Apache-2.0). Text never leaves the machine."""

from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer, Truncation

ort.disable_telemetry_events()  # nothing about this platform goes to the makers of the library

MAX_TOKENS = 512


class InjectionModel:
    def __init__(self, folder: str) -> None:
        options = ort.SessionOptions()
        options.intra_op_num_threads = (
            2  # by default one check takes every core and the other detectors time out
        )
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self._model = ort.InferenceSession(
            str(Path(folder) / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self._tokenizer = Tokenizer.from_file(str(Path(folder) / "tokenizer.json")).compile()
        self._inputs = {i.name for i in self._model.get_inputs()}

    def __call__(self, text: str) -> float:
        [e] = self._tokenizer.encode_batch([text], truncation=Truncation(MAX_TOKENS))
        feed = {"input_ids": e.ids, "attention_mask": e.attention_mask, "token_type_ids": e.type_ids}
        logits = np.asarray(
            self._model.run(
                None, {k: np.array([v], dtype=np.int64) for k, v in feed.items() if k in self._inputs}
            )[0]
        )[0]
        odds = np.exp(logits - logits.max())
        return float(odds[1] / odds.sum())
