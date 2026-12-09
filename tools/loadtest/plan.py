class PlanError(ValueError):
    pass


def load_plan(path):
    raise NotImplementedError


def judge(summaries, thresholds, allowed=(), other_p95=None):
    raise NotImplementedError


def save(name, data):
    raise NotImplementedError
