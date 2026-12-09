"""Okapi BM25 keyword retrieval. Deterministic, no embeddings, no external calls."""

import math
import re
from collections import Counter
from dataclasses import dataclass

_TOKEN = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    "a an and are as at be by did do does for from had has have how in is it its of on or "
    "that the their this to was were what when where which who whom why with".split()
)


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOPWORDS]


@dataclass(frozen=True)
class Hit:
    doc_id: str
    score: float


class BM25:
    def __init__(self, docs: dict[str, str], *, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self._ids = list(docs)
        self._tfs = [Counter(tokenize(docs[i])) for i in self._ids]
        self._lens = [sum(tf.values()) for tf in self._tfs]
        self._avgdl = sum(self._lens) / max(1, len(self._lens))
        df: Counter[str] = Counter()
        for tf in self._tfs:
            df.update(tf.keys())
        n = len(self._ids)
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int) -> list[Hit]:
        terms = tokenize(query)
        scores: list[tuple[float, int]] = []
        for idx, (tf, dl) in enumerate(zip(self._tfs, self._lens, strict=True)):
            s = 0.0
            for t in terms:
                f = tf.get(t)
                if f:
                    norm = f + self.k1 * (1 - self.b + self.b * dl / self._avgdl)
                    s += self._idf[t] * f * (self.k1 + 1) / norm
            if s > 0:
                scores.append((s, idx))
        # Highest score first; ties broken by corpus order so results are fully deterministic.
        scores.sort(key=lambda x: (-x[0], x[1]))
        return [Hit(self._ids[i], s) for s, i in scores[:k]]
