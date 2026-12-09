from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from math import ceil

OK = "ok"


@dataclass(frozen=True)
class Sample:
    ms: float
    kind: str


def percentile(values, q):
    """Ближайший ранг: меньшее значение, не меньшее q процентов выборки."""
    if not 0 < q <= 100:
        raise ValueError("q must be in (0, 100]")
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    return ordered[ceil(Fraction(q) * len(ordered) / 100) - 1]


def summarize(samples):
    """Перцентили считаются только по успешным ответам, остальные видны по видам ошибок."""
    done = [s.ms for s in samples if s.kind == OK]
    out = {"count": len(samples), "ok": len(done), "errors": dict(Counter(s.kind for s in samples if s.kind != OK))}
    for q in (50, 95, 99):
        out[f"p{q}"] = percentile(done, q) if done else None
    return out
