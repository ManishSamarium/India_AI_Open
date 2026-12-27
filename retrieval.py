"""Local character n-gram retrieval for spelling variations and short dish requests."""

import math
import re
from collections import Counter

from commerce import D


def features(text):
    words = re.findall("[a-z]+", text.lower())
    return Counter(
        w[i : i + 3]
        for word in words
        for w in ["^" + word + "$"]
        for i in range(len(w) - 2)
    )


class DishIndex:
    def __init__(self, names):
        names = sorted(set(names))
        counts = Counter(t for n in names for t in features(n))
        self.idf = {
            t: math.log((len(names) + 1) / (n + 1)) + 1 for t, n in counts.items()
        }
        self.docs = {n: self.vector(n) for n in names}

    def vector(self, text):
        v = {k: f * self.idf.get(k, 4) for k, f in features(text).items()}
        length = math.sqrt(sum(f * f for f in v.values())) or 1
        return {k: f / length for k, f in v.items()}

    def closest(self, text):
        query = self.vector(
            re.sub(
                r"\b(i|would|like|please|want|order|me|get|some|a|for|can|you|have|the|give|show|chahiye|mujhe)\b",
                "",
                text,
            )
        )
        score, name = max(
            (sum(w * query.get(k, 0) for k, w in v.items()), n)
            for n, v in self.docs.items()
        )
        return name if score >= 0.55 else None


index = DishIndex(d["name"].split(" (")[0] for d in D.values())
