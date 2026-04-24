"""
JSON Schema for the coordinator's final decision and the explicit escalation
rule. Kept separate so the eval harness can validate decisions without
importing the agent.
"""
from __future__ import annotations

from typing import Any

CATEGORIES = [
    "password_reset", "access_request", "hardware", "network",
    "software_bug", "security_incident", "other",
]
PRIORITIES = ["P1", "P2", "P3", "P4"]
ACTIONS = ["auto_resolve", "route_to_queue", "escalate_to_human"]
QUEUES = [
    "helpdesk_tier1", "helpdesk_tier2", "network_ops",
    "security_team", "app_support", "none",
]

DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["category", "priority", "action", "queue", "confidence", "reasoning"],
    "additionalProperties": False,
    "properties": {
        "category":   {"type": "string", "enum": CATEGORIES},
        "priority":   {"type": "string", "enum": PRIORITIES},
        "action":     {"type": "string", "enum": ACTIONS},
        "queue":      {"type": "string", "enum": QUEUES},
        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "reasoning":  {"type": "string", "minLength": 10, "maxLength": 600},
        "dollar_impact_bucket": {"type": "string", "enum": ["none", "lt_1k", "1k_10k", "gt_10k"]},
    },
}


def apply_escalation_rule(decision: dict[str, Any], user: dict[str, Any] | None) -> dict[str, Any]:
    """
    Deterministic escalation rule. Runs *after* the coordinator emits its JSON.

    Rule (pure function of its inputs):
        category=security_incident
        OR priority=P1
        OR confidence < 0.7
        OR user.account_flag='frozen' and action != 'escalate_to_human'
        OR dollar_impact_bucket='gt_10k'
        OR category='access_request'
        -> action becomes escalate_to_human (queue -> 'none')

    Returns the possibly-modified decision plus an `escalation_reasons` list for audit.
    """
    reasons: list[str] = []
    d = dict(decision)

    if d.get("category") == "security_incident":
        reasons.append("category=security_incident")
    if d.get("priority") == "P1":
        reasons.append("priority=P1")
    conf = d.get("confidence")
    if isinstance(conf, (int, float)) and conf < 0.7:
        reasons.append(f"confidence<0.7 ({conf:.2f})")
    if user and user.get("account_flag") == "frozen" and d.get("action") != "escalate_to_human":
        reasons.append("account_flag=frozen")
    if d.get("dollar_impact_bucket") == "gt_10k":
        reasons.append("dollar_impact_bucket=gt_10k")
    if d.get("category") == "access_request":
        reasons.append("access_request_never_auto")

    if reasons:
        d["action"] = "escalate_to_human"
        d["queue"] = "none" if d.get("category") != "security_incident" else d.get("queue", "security_team")
        if d.get("category") == "security_incident":
            d["queue"] = "security_team"
    d["escalation_reasons"] = reasons
    return d
