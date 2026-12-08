"""The paraphrase second-answer check of the stage-3 design (4.5.2), retrieval half: for every question of every set,
the LifeBench records nearest to it by BM25 (question words; question plus key value forms) and by meaning
(EmbeddingGemma, the model wcat ships, run locally on CPU), 30 each. A reader then decides whether any of them gives a
second answer to the question as asked of the archive's owner.

  python3 -I lb_paraphrase.py <v3-lb10 root> <out folder>   (run with the wcatbench venv: numpy, onnxruntime,
  tokenizers)

Writes the dev pack to <out>/dev-pack.json and every held-out and unanswerable pack to
<root>/sealed-checks/paraphrase-pack.json (mode 600, for the checks role): question, key answer, evidence text and the
candidate records. Prints counts only. Embeddings are cached in <out>/emb-<md5 of the LifeBench part>.npy.
"""

from __future__ import annotations

import collections
import hashlib
import json
import math
import os
import pathlib
import re
import sys

# Read when onnxruntime loads: without it ONNX Runtime writes its usage database under ~/.cache/Microsoft.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

import numpy as np
import onnxruntime as ort
import tokenizers

MODEL = pathlib.Path("/home/leemour/.cache/wcat-bench2/tools/r3/wcat-models/text/embeddinggemma")
TOP = 30
# The first 96 tokens hold a record's subject (a notification's app and title, a note's title, a photo's caption);
# the full length costs about 4 hours on this machine, 96 tokens about one.
MAX_TOKENS = 96
BATCH = 64
THREADS = 6
TOKEN = re.compile(r"[a-z0-9][a-z0-9'-]+")
STOP_TEXT = (
    "what when where which who whom whose why how did does do was were is are the and or but for with from into "
    "about after before again also any been both could each have just last like made many more most much must "
    "never next only other over said same should since some still such than that their them then there these "
    "they this those till under until very want went will would your you mine i me my we us our it its in on at "
    "to of by as be not no yes can get got one two first new old thing things time week month year day days "
    "today yesterday tomorrow remind tell know need think check a an finally actually end"
)
STOP = set(STOP_TEXT.split())
SETS = {
    "dev": "questions/dev/keys.json",
    "heldout-1": "sealed/heldout-1/keys-latest.json",
    "heldout-2": "sealed/heldout-2/keys-latest.json",
    "heldout-3": "sealed/heldout-3/keys-latest.json",
    "unans-1": "sealed/unans-1/keys.json",
}


def terms(text: str) -> list[str]:
    return [w for w in TOKEN.findall(text.lower()) if w not in STOP]


class BM25:
    def __init__(self, docs: list[str], k1: float = 1.2, b: float = 0.75) -> None:
        self.tf = [collections.Counter(terms(d)) for d in docs]
        self.len = np.array([sum(c.values()) for c in self.tf], dtype=np.float32)
        self.avg = float(self.len.mean())
        self.post: dict[str, list[int]] = collections.defaultdict(list)
        for i, c in enumerate(self.tf):
            for w in c:
                self.post[w].append(i)
        self.n, self.k1, self.b = len(docs), k1, b

    def top(self, query: str, k: int) -> list[int]:
        score = np.zeros(self.n, dtype=np.float32)
        for w in set(terms(query)):
            docs = self.post.get(w)
            if not docs:
                continue
            idf = math.log(1 + (self.n - len(docs) + 0.5) / (len(docs) + 0.5))
            tf = np.array([self.tf[i][w] for i in docs], dtype=np.float32)
            norm = tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * self.len[docs] / self.avg))
            score[docs] += idf * norm
        best = np.argsort(-score)[:k]
        return [int(i) for i in best if score[i] > 0]


class Embedder:
    def __init__(self) -> None:
        options = ort.SessionOptions()
        # The machine is shared with timed benchmark sessions: uncapped, this run took ~18 cores for 2 h and slowed a
        # pilot's searches to 60-140 s (lead, 2026-12-08)
        options.intra_op_num_threads = THREADS
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(MODEL / "onnx" / "model_q4.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self.tok = tokenizers.Tokenizer.from_file(str(MODEL / "tokenizer.json"))
        self.tok.enable_truncation(MAX_TOKENS)
        self.tok.enable_padding()

    def __call__(self, texts: list[str]) -> np.ndarray:
        out = []
        for start in range(0, len(texts), BATCH):
            enc = self.tok.encode_batch(texts[start : start + BATCH])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            vec = self.session.run(["sentence_embedding"], {"input_ids": ids, "attention_mask": mask})[0]
            out.append(vec / np.linalg.norm(vec, axis=1, keepdims=True))
            if (start // BATCH) % 100 == 0:
                print(f"embedded {start + len(enc)} of {len(texts)}", flush=True)
        return np.concatenate(out).astype(np.float16)


def main() -> int:
    root, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    raw = (root / "lifebench" / "records.jsonl").read_bytes()
    lb = [json.loads(line) for line in raw.splitlines() if line.strip()]
    corpus = {}
    for line in (root / "corpus" / "10x" / "corpus.jsonl").read_text().splitlines():
        r = json.loads(line)
        if r.get("writer") != "lifebench":
            corpus[r["id"]] = r
    texts = [r["text"] for r in lb]
    bm25 = BM25(texts)
    embed = Embedder()
    cache = out / f"emb-{hashlib.md5(raw, usedforsecurity=False).hexdigest()}.npy"
    if cache.exists():
        vectors = np.load(cache)
    else:
        vectors = embed([f"title: none | text: {t}" for t in texts])
        np.save(cache, vectors)
    packs: dict[str, list[dict]] = {}
    counts = {}
    for name, rel in SETS.items():
        keys = json.loads((root / rel).read_text())
        queries = [f"task: search result | query: {q.get('text', '')}" for q in keys]
        qvec = embed(queries).astype(np.float32)
        sims = qvec @ vectors.astype(np.float32).T
        items = []
        for q, sim in zip(keys, sims, strict=True):
            text = q.get("text", "")
            forms = " ".join(q.get("value_forms") or [])
            found = bm25.top(text, TOP) + bm25.top(f"{text} {forms}", TOP) + [int(i) for i in np.argsort(-sim)[:TOP]]
            picked = list(dict.fromkeys(found))
            items.append(
                {
                    "set": name,
                    "question_id": q["id"],
                    "question": text,
                    "answerable": q.get("answerable"),
                    "key_answer": q.get("answer"),
                    "value_forms": q.get("value_forms"),
                    "stale_forms": q.get("stale_forms"),
                    "evidence": [
                        {"id": e, "timestamp": corpus[e]["timestamp"], "text": corpus[e]["text"][:1500]}
                        for e in q.get("evidence") or []
                        if e in corpus
                    ],
                    "candidates": [
                        {
                            "id": lb[i]["id"],
                            "kind": lb[i]["kind"],
                            "timestamp": lb[i]["timestamp"],
                            "source": lb[i]["source"],
                            "author": lb[i]["author"],
                            "text": lb[i]["text"][:800],
                        }
                        for i in picked
                    ],
                }
            )
        packs[name] = items
        counts[name] = {"questions": len(items), "candidates": sum(len(i["candidates"]) for i in items)}
    (out / "dev-pack.json").write_text(json.dumps(packs["dev"], ensure_ascii=False, indent=1))
    private = root / "sealed-checks"
    private.mkdir(mode=0o700, exist_ok=True)
    sealed = private / "paraphrase-pack.json"
    sealed.write_text(json.dumps([i for n, v in packs.items() if n != "dev" for i in v], ensure_ascii=False, indent=1))
    sealed.chmod(0o600)
    print(json.dumps({"counts": counts, "dev_pack": str(out / "dev-pack.json"), "sealed_pack": str(sealed)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
