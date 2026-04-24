# Walkthrough — How the agent works end-to-end

A plain-English tour of what's in this repo and what happens when a ticket comes in. Written as a checkpoint during the build, so a future reader (or me, tomorrow) can pick up without re-reading every file.

## Repo layout as it stands now

```
hackathon/
├── .env                       # Bedrock + AWS_PROFILE env vars
├── CLAUDE.md                  # conventions file — teaches Claude how we work
├── smoke_test.py              # 10-line Agent SDK "hello" against Bedrock
├── docs/
│   ├── 01-mandate.md          # ADR-01: what the agent may/may not do
│   ├── 02-architecture-adr.md # ADR-02: coordinator+resolver diagram and why
│   └── 03-walkthrough.md      # this file
├── data/
│   ├── users.json             # fake directory: 8 users, 2 "frozen"
│   ├── kb.json                # fake knowledge base: 8 articles
│   ├── tickets.jsonl          # 17 normal tickets, each with expected labels
│   ├── tickets_adversarial.jsonl  # 8 tricky tickets (prompt injection etc.)
│   └── audit/                 # generated: routed_tickets.jsonl, password_resets.jsonl
├── tools/
│   └── mcp_server.py          # 4 custom tools exposed as MCP servers
├── agent/
│   ├── decision_schema.py     # JSON schema for decisions + escalation rule
│   ├── hooks.py               # PreToolUse hook (deterministic blocker)
│   └── coordinator.py         # the actual agent(s) + orchestrator
└── evals/
    └── results/               # JSONL logs of every triage run
```

## The big picture — how a ticket flows through

A ticket like T-0001 (`"I forgot my password..."`) goes through two independent LLM calls:

```
┌─ ticket JSON ───────────────────────────┐
│  {ticket_id, body, reporter_id, ...}    │
└──────────────┬──────────────────────────┘
               ▼
   ┌───────────────────────────┐
   │  STAGE 1: COORDINATOR     │
   │  (one LLM session)        │
   │                           │
   │  tools it can call:       │
   │   - user_lookup  (read)   │
   │   - kb_search    (read)   │
   │   - submit_decision       │   ← structured output tool
   └──────────────┬────────────┘
                  │
                  ▼
   args of submit_decision call
   = {category, priority, action, queue, confidence, reasoning}
                  │
                  ▼
   ┌───────────────────────────┐
   │  jsonschema.validate()    │
   │  -> if bad, retry up to 2x│
   └──────────────┬────────────┘
                  ▼
   ┌───────────────────────────┐
   │  apply_escalation_rule()  │   ← plain Python, deterministic
   │  if security / P1 /       │
   │     conf<0.7 / frozen /   │
   │     access_request →      │
   │     force escalate        │
   └──────────────┬────────────┘
                  │
         ┌────────┼─────────┐
         ▼        ▼         ▼
   auto_resolve  route   escalate
         │        │         │
         ▼        │         ▼
  STAGE 2         │      log + stop
  RESOLVER        │
  (new session!)  ▼
         │    (in future: create_ticket;
         │     right now the coordinator
         │     just records the decision)
         ▼
   ┌───────────────────────────┐
   │  PreToolUse HOOK fires    │   ← Python, not LLM
   │  before reset_password    │
   │  - AGENT_KILL_SWITCH?     │
   │  - account frozen?        │
   │  - injection markers in   │
   │    ticket body?           │
   │  any yes → DENY           │
   └──────────────┬────────────┘
                  ▼
           reset_password
         writes to audit log
```

## What actually happened on T-0001 (first end-to-end run)

The JSON output from our test showed:

1. **Coordinator** made 3 tool calls in one session:
   - `user_lookup(u001)` → `{account_flag: "active", department: "finance"}`
   - `kb_search("password reset account lockout")` → found KB article 001
   - `submit_decision(category=password_reset, action=auto_resolve, confidence=0.95, ...)`

2. **Escalation rule** inspected that decision. No escalation triggers hit (not security, not P1, conf≥0.7, account active, not access_request). Passed through unchanged.

3. **Resolver** started in a *fresh* `query()` session — crucially it has no memory of the coordinator's conversation. It only received this payload: `{user_id: "u001", ticket_id: "T-0001", reason: "..."}`.
   - Called `user_lookup(u001)` again (had to — fresh context)
   - Called `reset_password(...)`

4. **PreToolUse hook** intercepted `reset_password` before it ran. Checked: kill switch off, account active, ticket body clean. Allowed. Password reset executed, wrote `PWD-16296f94` to `data/audit/password_resets.jsonl`.

## The Agent SDK concepts we're now using

| Concept | Where it lives | Why it matters for the cert |
|---|---|---|
| **`@tool` decorator** | `tools/mcp_server.py` | Defines a custom tool with a name, description, and input schema. Each tool has a teaching description of *what it does and does NOT do*. |
| **`create_sdk_mcp_server`** | same file | Bundles tools into an MCP server that runs in-process. We made 3: `coordinator-tools`, `resolver-tools`, `submit`. |
| **`ClaudeAgentOptions`** | `coordinator.py` | The agent's config: model, system prompt, which MCP servers to connect, `allowed_tools` (least-privilege), max_turns. |
| **`query()`** | `coordinator.py` | Async generator that yields `AssistantMessage`, `ToolUseBlock`, `ResultMessage`. We parse the stream to pull out the decision. |
| **`HookMatcher` + PreToolUse** | `hooks.py` | Deterministic Python gate that fires *before* a tool call. Returns `permissionDecision: deny` to hard-block. The LLM can't route around it. |
| **Structured error envelope** | every tool | `{isError: true, code, guidance, detail}` so the agent can recover instead of re-reading a string. |
| **tool_use-as-structured-output** | `submit_decision` | The cert pattern: don't prompt-for-JSON, force a tool call with a schema. |
| **Fresh subagent context** | `run_resolver()` | Starting a new `query()` gives the resolver no coordinator history. This *is* the "Task subagents don't inherit context" pattern — just done explicitly. |

## What's deliberately not done yet

- **Eval harness** (Phase 4) — the thing that runs all 25 tickets and scores them.
- **`create_ticket` is defined but never called.** The coordinator emits `action=route_to_queue` but we haven't added a post-decision step that fires the tool. It's a 10-line addition when we want it.
- **Loop closure** (challenge 8) — human overrides aren't fed back anywhere.
