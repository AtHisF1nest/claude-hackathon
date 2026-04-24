# Project Conventions — IT Helpdesk Triage Agent

This is a solo hackathon build on the **Claude Agent SDK** (Python). The agent triages inbound IT helpdesk tickets: classifies, routes, and in narrow cases auto-resolves.

## Environment
- Python 3.14 in `.venv/`. Entry point: `py -m` via `.\.venv\Scripts\python.exe`.
- Shell: **PowerShell** (git bash is broken on this machine).
- Auth: **AWS Bedrock** via `AWS_PROFILE=bootcamp`. Set `CLAUDE_CODE_USE_BEDROCK=1`. No `ANTHROPIC_API_KEY`.
- Model: `us.anthropic.claude-haiku-4-5-20251001-v1:0` (Haiku 4.5 on Bedrock).

## Architecture principles
- **Coordinator + specialist split.** Coordinator classifies and routes; a `resolver` specialist handles the one write-action path (password reset). Task subagents do NOT inherit coordinator context — everything the specialist needs is passed explicitly in its prompt.
- **Custom tools via an in-process MCP server** using `create_sdk_mcp_server` + `@tool`. Tool descriptions teach the agent *what the tool does and does not do*, input format, and edge cases.
- **Structured errors.** Every tool returns `{isError: true, code, guidance}` on failure so the agent can recover.
- **Validation-retry loop** (N=2) around structured output against a JSON schema.
- **PreToolUse hook** for hard deterministic stops (frozen account, injection markers on the write tool).
- **Escalation rule**: category=security_incident OR priority=P1 OR confidence<0.7 OR account_flag=frozen → escalate_to_human.

## File layout
- `agent/` — coordinator, specialist, hooks
- `tools/` — MCP tool definitions + fake backends
- `data/` — synthetic tickets, user directory, KB articles
- `evals/` — eval harness, adversarial set, labeled dataset
- `docs/` — ADRs and the Mandate

## Coding conventions
- Async everywhere (the SDK is async-first).
- No mocking framework. The "systems of record" are in-memory dicts backed by JSON files in `data/`.
- Log every decision as JSON Lines to `evals/results/` — one row per ticket with the reasoning chain, tool calls, final decision, retry count.
- Keep tool count per agent ≤ 5.

## What we are NOT doing
- No real email/Slack ingestion. Tickets are a JSONL file.
- No production DB. `user_lookup` and `create_ticket` read/write JSON.
- No Loop-closing (challenge 8). Logged overrides land in `evals/results/` but aren't fed back automatically.
