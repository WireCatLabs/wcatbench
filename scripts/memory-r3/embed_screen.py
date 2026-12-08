"""The N1 embedding screen's model run, kept in its own process so it can run with no network at all:

    bwrap --unshare-net ... python -I scripts/memory-r3/embed_screen.py <model dir> <in.json> <out.json>

in.json: {"queries": {id: text}, "passages": {id: text}, "threshold": float, "top_k": int}
out.json: {query id: [[passage id, cosine], ...]} with the top_k passages at or above the threshold.

The model is the local multilingual-e5-small (ONNX, quantised) that WireCat ships; its tokenizer is read from the
file, never from a hub. ONNX Runtime's own telemetry is switched off as well, though the sandbox has no route out.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# Read when onnxruntime loads; `ort.disable_telemetry_events()` still lets it write its usage database under
# ~/.cache/Microsoft (strace, 1.32.0, cli-testing performance/search/embedding-speed).
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

BATCH = 16
MAX_TOKENS = 256


def embed(session: ort.InferenceSession, tokenizer: Tokenizer, texts: list[str]) -> np.ndarray:
    out = []
    names = {i.name for i in session.get_inputs()}
    for start in range(0, len(texts), BATCH):
        encoded = tokenizer.encode_batch(texts[start : start + BATCH])
        ids = np.array([e.ids for e in encoded], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in names:
            feed["token_type_ids"] = np.zeros_like(ids)
        hidden = session.run(None, feed)[0]
        pooled = (hidden * mask[..., None]).sum(1) / mask.sum(1, keepdims=True)
        out.append(pooled / np.linalg.norm(pooled, axis=1, keepdims=True))
    return np.vstack(out) if out else np.zeros((0, 384))


def main(model: Path, source: Path, target: Path) -> None:
    request = json.loads(source.read_text())
    tokenizer = Tokenizer.from_file(str(model / "tokenizer.json"))
    tokenizer.enable_truncation(MAX_TOKENS)
    tokenizer.enable_padding()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    session = ort.InferenceSession(
        str(model / "onnx" / "model_quantized.onnx"), options, providers=["CPUExecutionProvider"]
    )
    qids, pids = list(request["queries"]), list(request["passages"])
    queries = embed(session, tokenizer, [f"query: {request['queries'][q]}" for q in qids])
    passages = embed(session, tokenizer, [f"passage: {request['passages'][p]}" for p in pids])
    result = {}
    if len(qids) and len(pids):
        scores = queries @ passages.T
        for row, qid in enumerate(qids):
            order = np.argsort(-scores[row])[: request["top_k"]]
            result[qid] = [
                [pids[i], round(float(scores[row, i]), 4)] for i in order if scores[row, i] >= request["threshold"]
            ]
    target.write_text(json.dumps(result))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
