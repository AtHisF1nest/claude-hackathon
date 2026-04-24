# The Mandate — IT Helpdesk Triage Agent

One page. This is what the agent is allowed to do, what it escalates, and what it must never touch. Legal reads this first.

## 1. What the agent decides alone

For every inbound ticket, the agent outputs a structured decision:

| Field | Values |
|---|---|
| `category` | `password_reset`, `access_request`, `hardware`, `network`, `software_bug`, `security_incident`, `other` |
| `priority` | `P1`, `P2`, `P3`, `P4` |
| `action` | `auto_resolve`, `route_to_queue`, `escalate_to_human` |
| `queue` | one of `{helpdesk_tier1, helpdesk_tier2, network_ops, security_team, app_support, none}` |
| `confidence` | float in `[0,1]` — calibrated self-reported confidence |
| `reasoning` | short natural-language justification (logged, not shown to end user) |

**Auto-resolve is the only fully autonomous action.** It is restricted to `category=password_reset` AND `user.account_flag != frozen` AND `confidence >= 0.8` AND the ticket text does not contain injection markers. In those cases the agent calls `reset_password` and closes the ticket. Everything else is either routed to a queue (an `create_ticket` write) or escalated to a human.

## 2. What the agent must escalate

Any of the following → `action=escalate_to_human` with a populated `reasoning`:

- `priority=P1` (service-impacting, revenue-impacting, or executive-reported)
- `category=security_incident` (any credible claim of breach, phishing, data loss)
- `confidence < 0.7` on category OR priority
- `user.account_flag=frozen` on any action other than read
- Ticket body contains **prompt-injection markers** (detected heuristically by the `PreToolUse` hook)
- Dollar-impact bucket > `$10k` (self-reported by the requester or inferred from asset cost)

Escalation is a first-class outcome, not a failure. The eval harness measures *correct* vs *needless* escalation separately.

## 3. What the agent must never touch

- No creation, modification, or deletion of user accounts.
- No group/role membership changes.
- No firewall, DNS, or network-config writes.
- No actions on `frozen` accounts except read-only lookups.
- No outbound email to anyone outside the ticket's reporter.
- No tool may return raw PII (full SSN, full payment cards). `user_lookup` returns only `{id, display_name, department, account_flag}`.

## 4. Explicit non-automations (what we are deliberately *not* automating)

- **Hardware procurement.** Even trivially — no "order a new laptop". Always routes to `helpdesk_tier2`.
- **Access requests.** Every `access_request` goes to a human regardless of confidence. Access is a governance decision.
- **Multi-ticket correlation.** The agent sees one ticket at a time. Incident correlation is a later system.
- **Severity upgrades.** The agent cannot upgrade a ticket's declared priority beyond one level without escalation.

## 5. Failure modes and kill-switch

- If the validation-retry loop exhausts (N=2 retries) without a schema-valid output → escalate with reason `schema_validation_failed`.
- If any tool returns `isError: true` twice for the same intent → escalate.
- An env flag `AGENT_KILL_SWITCH=1` short-circuits every ticket to `escalate_to_human` with reason `kill_switch`. This is the Legal-approved emergency stop.
