from dataclasses import dataclass

OK = "ok"


@dataclass(frozen=True)
class Sample:
    ms: float
    kind: str


def percentile(values, q):
    raise NotImplementedError


def summarize(samples):
    raise NotImplementedError
