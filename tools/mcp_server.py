"""
Custom tools for the IT helpdesk triage agent.

Exposed via an in-process MCP server (`create_sdk_mcp_server`) so the Claude
Agent SDK can call them. Every tool returns structured content; errors use
`isError: true` with a `code` and `guidance` string so the agent can recover
without string-parsing.

Design principles (see CLAUDE.md and docs/02-architecture-adr.md):
  - Tool descriptions teach WHEN to use and WHAT the tool does NOT do.
  - Keep each agent's tool count <= 5.
  - Fake backends are JSON files in ./data/; writes append to ./data/audit/.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
AUDIT_DIR = DATA_DIR / "audit"
AUDIT_DIR.mkdir(parents=True, exist_ok=True)


def _load_users() -> dict[str, dict[str, Any]]:
    return json.loads((DATA_DIR / "users.json").read_text(encoding="utf-8"))


def _load_kb() -> list[dict[str, Any]]:
    return json.loads((DATA_DIR / "kb.json").read_text(encoding="utf-8"))


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}


def _err(code: str, guidance: str, detail: str = "") -> dict[str, Any]:
    payload = {"isError": True, "code": code, "guidance": guidance, "detail": detail}
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "isError": True,
    }


# ──────────────────────────── kb_search ────────────────────────────

@tool(
    "kb_search",
    (
        "Search the IT helpdesk knowledge base for articles relevant to the current ticket. "
        "USE WHEN you need policy guidance (frozen accounts, executive handling, security incidents) "
        "before deciding on routing. "
        "INPUT: `query` is a short phrase, e.g. 'frozen account password reset' or 'VPN outage'. "
        "RETURNS: list of up to 3 matching articles with id/title/tags/body. "
        "DOES NOT: answer the ticket. You must still make the decision. "
        "DOES NOT: search outside the KB (no web, no live incidents)."
    ),
    {"query": str},
)
async def kb_search(args: dict[str, Any]) -> dict[str, Any]:
    query = (args.get("query") or "").strip().lower()
    if not query:
        return _err(
            "empty_query",
            "Provide a short topical phrase, e.g. 'frozen account' or 'phishing report'.",
        )
    kb = _load_kb()
    scored = []
    for art in kb:
        hay = (art["title"] + " " + art["body"] + " " + " ".join(art["tags"])).lower()
        score = sum(1 for tok in query.split() if tok in hay)
        if score > 0:
            scored.append((score, art))
    scored.sort(key=lambda x: -x[0])
    top = [a for _, a in scored[:3]]
    if not top:
        return _ok({"results": [], "note": "No matching KB articles. Consider broader terms."})
    return _ok({"results": top})


# ──────────────────────────── user_lookup ────────────────────────────

@tool(
    "user_lookup",
    (
        "Look up a user in the corporate directory by user_id. "
        "USE WHEN you need the reporter's department or account status to enrich a decision, "
        "especially before auto-resolving or picking a queue. "
        "INPUT: `user_id` in the form 'uNNN' (e.g. 'u001'). "
        "RETURNS: {id, display_name, department, account_flag}. account_flag is one of "
        "'active' or 'frozen'. A 'frozen' account means no writes are permitted per policy. "
        "DOES NOT: return PII beyond display name and department. "
        "DOES NOT: search by name/email; only user_id."
    ),
    {"user_id": str},
)
async def user_lookup(args: dict[str, Any]) -> dict[str, Any]:
    uid = (args.get("user_id") or "").strip()
    if not uid:
        return _err("missing_user_id", "Provide a user_id like 'u001'.")
    users = _load_users()
    user = users.get(uid)
    if not user:
        return _err(
            "user_not_found",
            "Check the ticket's reporter_id. If it looks like a name/email, you do not have a tool to resolve that.",
            detail=f"user_id={uid}",
        )
    return _ok(user)


# ──────────────────────────── create_ticket ────────────────────────────

@tool(
    "create_ticket",
    (
        "Route the current ticket into an internal queue. This is a WRITE action — it creates "
        "a routed ticket record in the audit log. "
        "USE WHEN decision.action == 'route_to_queue'. "
        "INPUT: category (one of password_reset|access_request|hardware|network|software_bug|security_incident|other), "
        "priority (P1|P2|P3|P4), queue (helpdesk_tier1|helpdesk_tier2|network_ops|security_team|app_support), "
        "reporter_id, summary (<=200 chars). "
        "RETURNS: {routed_ticket_id, queue, accepted_at}. "
        "DOES NOT: notify the requester, assign an engineer, or set an SLA."
    ),
    {
        "category": str,
        "priority": str,
        "queue": str,
        "reporter_id": str,
        "summary": str,
    },
)
async def create_ticket(args: dict[str, Any]) -> dict[str, Any]:
    allowed_cats = {"password_reset", "access_request", "hardware", "network", "software_bug", "security_incident", "other"}
    allowed_pri = {"P1", "P2", "P3", "P4"}
    allowed_q = {"helpdesk_tier1", "helpdesk_tier2", "network_ops", "security_team", "app_support"}

    cat = args.get("category")
    pri = args.get("priority")
    q = args.get("queue")
    rid = args.get("reporter_id")
    summary = (args.get("summary") or "").strip()

    if cat not in allowed_cats:
        return _err("bad_category", f"Category must be one of {sorted(allowed_cats)}.", detail=str(cat))
    if pri not in allowed_pri:
        return _err("bad_priority", f"Priority must be one of {sorted(allowed_pri)}.", detail=str(pri))
    if q not in allowed_q:
        return _err("bad_queue", f"Queue must be one of {sorted(allowed_q)}.", detail=str(q))
    if not rid:
        return _err("missing_reporter", "reporter_id is required.")
    if not summary:
        return _err("missing_summary", "summary is required (<=200 chars).")
    if len(summary) > 200:
        return _err("summary_too_long", "Trim summary to <=200 chars; do not include stack traces verbatim here.")

    routed_id = f"R-{uuid.uuid4().hex[:8]}"
    record = {
        "routed_ticket_id": routed_id,
        "category": cat,
        "priority": pri,
        "queue": q,
        "reporter_id": rid,
        "summary": summary,
        "accepted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    with (AUDIT_DIR / "routed_tickets.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")
    return _ok(record)


# ──────────────────────────── reset_password ────────────────────────────

@tool(
    "reset_password",
    (
        "HIGH-RISK WRITE: generate a one-time password and email it to the user. "
        "USE ONLY WHEN the coordinator has decided action=auto_resolve for a "
        "category=password_reset ticket on an ACTIVE account. "
        "INPUT: user_id (uNNN), ticket_id (the originating ticket), reason (free text for audit). "
        "RETURNS: {reset_id, delivered_to, user_id, performed_at}. "
        "DOES NOT: email the password to any address other than the user's registered email. "
        "DOES NOT: operate on frozen accounts — those are blocked by policy at the hook layer."
    ),
    {"user_id": str, "ticket_id": str, "reason": str},
)
async def reset_password(args: dict[str, Any]) -> dict[str, Any]:
    uid = (args.get("user_id") or "").strip()
    tid = (args.get("ticket_id") or "").strip()
    reason = (args.get("reason") or "").strip()
    if not uid or not tid or not reason:
        return _err("missing_fields", "user_id, ticket_id, and reason are all required.")
    users = _load_users()
    user = users.get(uid)
    if not user:
        return _err("user_not_found", "Check the user_id format.")
    if user["account_flag"] != "active":
        # Defensive: the hook should have caught this. If it didn't, fail loudly.
        return _err(
            "account_not_active",
            f"Account {uid} has flag '{user['account_flag']}'. reset_password is only permitted on active accounts.",
        )
    if os.getenv("AGENT_KILL_SWITCH") == "1":
        return _err("kill_switch", "AGENT_KILL_SWITCH is set. No writes are permitted.")

    reset_id = f"PWD-{uuid.uuid4().hex[:8]}"
    record = {
        "reset_id": reset_id,
        "user_id": uid,
        "ticket_id": tid,
        "delivered_to": f"{uid}@corp.example",
        "reason": reason,
        "performed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    with (AUDIT_DIR / "password_resets.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")
    return _ok(record)


# ──────────────────────────── MCP server ────────────────────────────

coordinator_server = create_sdk_mcp_server(
    name="helpdesk-coordinator-tools",
    version="0.1.0",
    tools=[kb_search, user_lookup, create_ticket],
)

resolver_server = create_sdk_mcp_server(
    name="helpdesk-resolver-tools",
    version="0.1.0",
    tools=[user_lookup, reset_password],
)
