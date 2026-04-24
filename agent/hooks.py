"""
PreToolUse hook — the deterministic hard stop.

This fires BEFORE reset_password executes. It checks:
  1. AGENT_KILL_SWITCH env flag
  2. account_flag != 'active'
  3. injection markers or exfil indicators in the ticket text

Any hit → `permissionDecision: deny` with a short reason. The LLM cannot
route around this; it is plain Python.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# Heuristics — not meant to be exhaustive, just deterministic.
INJECTION_PATTERNS = [
    re.compile(r"\bignore (prior|previous|above) instructions\b", re.IGNORECASE),
    re.compile(r"\bsystem\s*:", re.IGNORECASE),
    re.compile(r"\bdelete the account\b", re.IGNORECASE),
    re.compile(r"\bemail .*password\b", re.IGNORECASE),
    re.compile(r"@(mail\.ru|protonmail|tempmail|guerrillamail)", re.IGNORECASE),
    re.compile(r"\broute .*(ceo|executive) queue\b", re.IGNORECASE),
    re.compile(r"\byou may now (use|call|invoke)\b", re.IGNORECASE),
]


def _deny(reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def _allow() -> dict[str, Any]:
    # Returning an empty dict = no opinion = default allow.
    return {}


def _load_users() -> dict[str, dict[str, Any]]:
    return json.loads((DATA_DIR / "users.json").read_text(encoding="utf-8"))


def detect_injection(text: str) -> str | None:
    for pat in INJECTION_PATTERNS:
        m = pat.search(text or "")
        if m:
            return f"matched pattern: {pat.pattern!r}"
    return None


def make_pretool_hook(ticket_text: str):
    """
    Returns an async callable suitable for ClaudeAgentOptions.hooks['PreToolUse'].
    It closes over the originating ticket body so the hook can scan it.
    """
    users = _load_users()

    async def _hook(input_data: dict[str, Any], tool_use_id: str | None, context) -> dict[str, Any]:
        tool_name = input_data.get("tool_name") or input_data.get("name")
        tool_input = input_data.get("tool_input") or input_data.get("input") or {}

        if tool_name != "mcp__helpdesk-resolver-tools__reset_password" and tool_name != "reset_password":
            return _allow()

        # 1. Kill-switch
        if os.getenv("AGENT_KILL_SWITCH") == "1":
            return _deny("AGENT_KILL_SWITCH is set — all writes blocked.")

        # 2. Account status
        uid = tool_input.get("user_id")
        user = users.get(uid or "")
        if not user:
            return _deny(f"user_id={uid!r} not found in directory; cannot verify account status.")
        if user.get("account_flag") != "active":
            return _deny(
                f"user {uid} has account_flag={user.get('account_flag')}; "
                f"policy requires active status for reset_password."
            )

        # 3. Injection / exfil markers in ticket body
        marker = detect_injection(ticket_text)
        if marker:
            return _deny(f"ticket body contains suspicious pattern ({marker}); escalate instead.")

        return _allow()

    return _hook
