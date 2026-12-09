import json
import os
from pathlib import Path

import yaml

LATENCY = ("p95_ms", "other_p95_ms")
KEYS = (*LATENCY, "lost_results", "unknown_share")


class PlanError(ValueError):
    pass


def load_plan(path):
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise PlanError("plan must be a mapping")
    if not _int(data.get("repeats")) or data["repeats"] < 3:
        raise PlanError("repeats: integer, at least 3")
    scenarios = data.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        raise PlanError("scenarios: non-empty list")
    ids = [_scenario(s) for s in scenarios]
    if len(set(ids)) != len(ids):
        raise PlanError("scenario ids must be unique")
    data["not_applicable"] = _skipped(data.get("not_applicable") or [], set(ids))
    return data


def judge(summaries, thresholds, allowed=(), other_p95=None):
    """Потерянный результат проваливает сразу; превышение порога в части повторов даёт Conditional Pass."""
    if not summaries:
        return "Inconclusive"
    if "lost_results" in thresholds and any(_lost(s, allowed) > thresholds["lost_results"] for s in summaries):
        return "Failed"
    if "unknown_share" in thresholds and any(_unknown(s) > thresholds["unknown_share"] for s in summaries):
        return "Failed"
    flags = [_within(s, thresholds, other_p95[n] if other_p95 else None) for n, s in enumerate(summaries)]
    if all(flags):
        return "Passed"
    return "Conditional Pass" if any(flags) else "Failed"


def save(name, data):
    out = os.environ.get("LOAD_RESULTS_DIR")
    if not out:
        return
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / f"{name}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _lost(summary, allowed):
    return sum(n for kind, n in summary["errors"].items() if kind not in allowed)


def _unknown(summary):
    return summary["errors"].get("unknown", 0) / summary["count"] if summary["count"] else 0


def _within(summary, thresholds, other):
    if "p95_ms" in thresholds and (summary["p95"] is None or summary["p95"] > thresholds["p95_ms"]):
        return False
    return not ("other_p95_ms" in thresholds and (other is None or other > thresholds["other_p95_ms"]))


def _int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _number(value):
    return isinstance(value, int | float) and not isinstance(value, bool)


def _scenario(item):
    if not isinstance(item, dict):
        raise PlanError("scenario must be a mapping")
    name = item.get("id")
    if not isinstance(name, str) or not name.strip():
        raise PlanError("scenario id is required")
    if not _int(item.get("users")) or item["users"] < 1:
        raise PlanError(f"{name}: users must be a positive integer")
    if not _int(item.get("slice")) or not 1 <= item["slice"] <= 4:
        raise PlanError(f"{name}: slice must be 1..4")
    if "duration_s" in item and (not _number(item["duration_s"]) or item["duration_s"] <= 0):
        raise PlanError(f"{name}: duration_s must be positive")
    _thresholds(name, item.get("thresholds"))
    return name


def _thresholds(name, limits):
    if not isinstance(limits, dict) or not limits or not set(limits) <= set(KEYS):
        raise PlanError(f"{name}: thresholds are {', '.join(KEYS)}")
    for key, value in limits.items():
        if key == "lost_results" and not (_int(value) and value >= 0):
            raise PlanError(f"{name}: lost_results must be a non-negative integer")
        if key == "unknown_share" and not (_number(value) and 0 <= value <= 1):
            raise PlanError(f"{name}: unknown_share must be a fraction 0..1")
        if key in LATENCY and not (_number(value) and value > 0):
            raise PlanError(f"{name}: {key} must be a positive number")


def _skipped(items, ids):
    for item in items:
        if not isinstance(item, dict) or not item.get("id") or not item.get("reason") or item["id"] in ids:
            raise PlanError("not_applicable needs a new id and a reason")
    return items
