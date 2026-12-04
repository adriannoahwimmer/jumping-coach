"""Rule engine: metrics in, exactly one tip out. The rules live in rules.yaml."""
from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

import yaml

RULES_FILE = Path(__file__).resolve().parent / "rules.yaml"


@lru_cache(maxsize=4)
def _load(path: str, mtime: float) -> dict:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    tips = data.get("tips") or {}
    for i, rule in enumerate(data.get("rules") or []):
        if rule.get("tip") not in tips:
            raise ValueError(f"rules.yaml: rule {i + 1} refers to unknown tip {rule.get('tip')!r}")
    return data


def load_rules(path: Path = RULES_FILE) -> dict:
    """Parsed rules file; re-read automatically when the file changes."""
    return _load(str(path), path.stat().st_mtime)


def _number(values: dict, name: str) -> float | None:
    value = values.get(name)
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(value) else value


def _holds(condition: dict, values: dict) -> bool | None:
    """True/False, or None when the metric was not measured."""
    value = _number(values, condition["metric"])
    if value is None:
        return None
    if "below" in condition and not value < condition["below"]:
        return False
    if "above" in condition and not value > condition["above"]:
        return False
    return True


def rule_matches(rule: dict, values: dict) -> bool:
    all_conditions = rule.get("all") or []
    any_conditions = rule.get("any") or []
    for condition in all_conditions:
        if _holds(condition, values) is not True:   # false or not measured
            return False
    if any_conditions and not any(_holds(c, values) is True for c in any_conditions):
        return False
    return True


def _derived(values: dict) -> dict:
    """Extra numbers that only exist to make the explanation sentences read well."""
    extra = dict(values)
    if _number(values, "hip_share") is not None:
        extra["hip_share_pct"] = 100.0 * values["hip_share"]
    if _number(values, "approach_travel_body") is not None:
        extra["approach_travel_pct"] = 100.0 * values["approach_travel_body"]
    if _number(values, "arm_peak_velocity_time_s") is not None:
        extra["arm_peak_velocity_time_ms"] = 1000.0 * values["arm_peak_velocity_time_s"]
    return extra


def choose_tip(values: dict, rules: dict | None = None) -> dict:
    """The one tip for this jump: id, category, title, text to say, and the reason."""
    rules = rules or load_rules()
    tips = rules["tips"]
    chosen = None
    for rule in rules["rules"]:
        if rule_matches(rule, values):
            chosen = rule["tip"]
            break
    if chosen is None:
        chosen = rules["rules"][-1]["tip"]
    tip = tips[chosen]
    try:
        why = str(tip.get("why", "")).format(**_derived(values))
    except (KeyError, ValueError, TypeError):
        why = ""   # a number for the explanation is missing: say nothing rather than nonsense
    category = tip.get("category", "technique")
    return {
        "id": chosen,
        "category": category,
        "category_label": (rules.get("categories") or {}).get(category, category),
        "title": tip["title"],
        "text": tip["say"],
        "why": why,
        "source": "template",
    }
