"""Bounded follow-up retrieval inside the caller's already scoped candidates."""
import math
import os
from functools import lru_cache
from pathlib import Path
from threading import Lock


def recover(topics, scores, selected, weight, limit):
    """Find missing combinations of terms, requiring co-occurrence in one body."""
    if limit < 3 or len(topics) < 2 or not selected:
        return []
    extra = []
    for topic in topics:
        if len(topic) < 3:
            continue
        total = weight(topic)
        if not total:
            continue

        def support(i):
            return weight(topic & scores[i][1])

        current = max(map(support, selected + extra))
        if current >= total * 0.65:
            continue
        best = max(scores, key=lambda i: (support(i), scores[i][0], -i))
        value = support(best)
        if (value >= total * 0.45 and value > current * 1.35
                and len(topic & scores[best][1]) >= 3):
            extra.append(best)
            if len(extra) >= min(2, limit // 3):
                break
    return extra


_lock = Lock()


@lru_cache(maxsize=1)
def _load(directory):
    import onnxruntime as ort
    from tokenizers import Tokenizer

    root = Path(directory)
    tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=512)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.enable_cpu_mem_arena = False
    model = ort.InferenceSession(str(root / "onnx/model_int8.onnx"), options,
                                 providers=["CPUExecutionProvider"])
    return tokenizer, model


def _predict(directory, query, passages):
    import numpy as np

    with _lock:
        tokenizer, model = _load(directory)
        values = []
        for passage in passages:
            tokens = tokenizer.encode(query, passage)
            fields = {"input_ids": tokens.ids, "attention_mask": tokens.attention_mask,
                      "token_type_ids": tokens.type_ids}
            inputs = {key.name: np.asarray([fields[key.name]], dtype=np.int64)
                      for key in model.get_inputs()}
            values.append(float(model.run(None, inputs)[0].item()))
        return values


def semantic_order(query, candidates, scores, selected, protected):
    """Fuse local pair scores with sparse rank. Keep reserved source slots."""
    directory = os.getenv("ANSHE_QA_RERANK_DIR")
    if not directory or len(selected) < 2:
        return selected, ""
    shortlist = list(dict.fromkeys(selected + sorted(
        scores, key=lambda i: scores[i][0], reverse=True)[:16]))[:max(16, len(selected))]
    passages = [str(candidates[i].get("source_heading") or "")[:160] + "\n" +
                candidates[i]["text"][:2400] for i in shortlist]
    try:
        logits = _predict(directory, query[:1024], passages)
        if len(logits) != len(shortlist) or not all(map(math.isfinite, logits)):
            raise ValueError("invalid pair scores")
    except Exception:
        return selected, "本地语义重排不可用，已保留规则排序。"
    pairs = dict(zip(shortlist, logits))
    positions = {i: n for n, i in enumerate(shortlist)}
    semantic = sorted(shortlist, key=pairs.get, reverse=True)
    ranks = {i: n for n, i in enumerate(semantic)}
    ordered = sorted((i for i in shortlist if i not in protected),
                     key=lambda i: positions[i] + 1.5 * ranks[i])
    free = iter(ordered)
    return [i if i in protected else next(free) for i in selected], ""
