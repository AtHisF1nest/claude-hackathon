# ADR-02 — Agent Architecture

**Status:** Accepted · **Date:** 2026-04-24 · **Owner:** Solo hack team

## Context

The Mandate (ADR-01) requires the agent to ingest one ticket, make a bounded decision across `category`/`priority`/`action`/`queue`, and in a narrow case execute a write (password reset). Legal needs a replayable audit trail and a hard stop that isn't probabilistic.

## Decision

Two-stage loop on the Claude Agent SDK, coordinator + resolver specialist, with explicit context isolation between them.

```
┌──────────────────────────────────────────────────────────────────┐
│  ingest(ticket.jsonl row)                                        │
│      │                                                            │
│      ▼                                                            │
│  ┌──────────────────┐   tools: kb_search, user_lookup            │
│  │   COORDINATOR    │ ──────────────────────────────▶             │
│  │   (classify,     │                                             │
│  │    enrich,       │ ◀── structured JSON (validated N=2)         │
│  │    decide)       │                                             │
│  └────────┬─────────┘                                             │
│           │                                                       │
│           ├── action=route_to_queue  ── calls create_ticket      │
│           ├── action=escalate_to_human ── logs reason, stops     │
│           └── action=auto_resolve ────────┐                      │
│                                            │                      │
│               (FRESH SESSION — no coordinator context)            │
│                                            ▼                      │
│                             ┌──────────────────────────┐          │
│                             │    RESOLVER SPECIALIST   │          │
│                             │    tools: user_lookup,   │          │
│                             │           reset_password │          │
│                             │    system prompt: narrow │          │
│                             └────────────┬─────────────┘          │
│                                          │                        │
│                              PreToolUse hook (hard block)         │
│                              checks: frozen account,              │
│                                      injection markers,           │
│                                      kill-switch                  │
│                                          │                        │
│                                          ▼                        │
│                                   reset_password                  │
└──────────────────────────────────────────────────────────────────┘
```

## Key choices

1. **Coordinator-as-main, specialist-as-fresh-query.** The resolver runs in a *separate* `query()` call with its own system prompt and its own tool allowlist. No shared message history. The coordinator passes only what the resolver needs: `{user_id, reason, ticket_id}` — nothing else. This enforces the "Task subagents do not inherit coordinator context" rule from first principles: a new session literally has no prior context to inherit.
2. **Tool scoping.** Coordinator gets `kb_search`, `user_lookup`, `create_ticket`. Resolver gets `user_lookup`, `reset_password`. Four tools each — under the cert's reliability-dropoff threshold.
3. **`stop_reason` handling.** Coordinator loop terminates on `stop_reason == "end_turn"` with a schema-valid JSON blob, OR on `num_turns >= 6`, OR on second consecutive validation failure. Tool-call loops use the SDK's `ResultMessage` as the authoritative stop signal, not text parsing.
4. **Validation-retry.** The coordinator's final response is parsed against a JSON Schema. Schema failure → the specific validator error is appended as a user message, and we retry. Max 2 retries; exhaustion → escalate with reason `schema_validation_failed`.
5. **PreToolUse hook as hard stop.** `reset_password` is gated by a deterministic Python check of (account_flag, injection markers, kill-switch flag). The hook decides `deny` and returns a short reason. The LLM never sees a way around it — the tool call is rejected before execution.
6. **Escalation rule is explicit, not vibes.** The rule is a pure function of `(category, priority, confidence, account_flag, dollar_impact_bucket)`. It runs after the coordinator emits its JSON. This produces consistent escalation behavior — same input, same decision, every time.
7. **Everything logged.** Each ticket produces one row in `evals/results/run-<timestamp>.jsonl` with: input, all tool calls, retry count and reason, final decision, which path was taken, total tokens, total duration.

## Consequences

- (+) Replayable: the log is enough to rebuild any decision without re-running.
- (+) Testable: the eval harness swaps the dataset but reuses the exact same code paths.
- (+) Legal-defensible: the hook + escalation rule are deterministic Python; only classification uses the LLM.
- (−) Two LLM calls for auto-resolve cases instead of one. Acceptable: auto-resolve is the rare path, and context isolation is worth it.
- (−) No true streaming UX. For a triage agent running on inbound queue, latency is not the priority; correctness is.

## What we considered and rejected

- **Single-agent with all tools.** Simpler, but gives the LLM `reset_password` even on non-reset tickets. Violates least-privilege.
- **Parse output text for decisions.** Rejected: `tool_use` with a JSON Schema is the cert-blessed pattern. No string parsing of LLM output.
- **Auto-escalate on any tool error.** Rejected: tool errors can be recoverable (wrong input format). Only 2 consecutive same-intent errors escalate.
