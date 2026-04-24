# Team Solo Island Challenge

## Participants
- Marcin Siekierski — All roles (PM, architect, developer, QA)

## Scenario
Scenario 5: Agentic Solution — IT helpdesk triage agent built on the **Claude Agent SDK** (Python), routing inbound tickets through **AWS Bedrock** (Haiku 4.5).

## What We Built

A two-stage triage agent that ingests an IT helpdesk ticket and decides — autonomously — one of three outcomes: **auto-resolve** (password resets on active accounts only), **route to one of five internal queues**, or **escalate to a human**. The agent is a coordinator that classifies and enriches via a knowledge base and user directory, plus a separate resolver specialist that runs in a fresh LLM session (zero inherited context) and is the only path allowed to touch the write tool. Writes are gated by a deterministic Python `PreToolUse` hook that hard-blocks on frozen accounts, injection markers in the ticket body, or an `AGENT_KILL_SWITCH` env flag.

Everything that can be faked cheaply *is* faked: the user directory (`data/users.json`), the knowledge base (`data/kb.json`), and the queue backends (writes append to `data/audit/*.jsonl`). What is **real**: the Agent SDK integration, the MCP tool server, the coordinator's tool-use-based structured output pattern, the JSON Schema validator with a retry loop, the escalation rule (pure Python), the PreToolUse hook, and an end-to-end run that demonstrably auto-resolves an easy ticket and produces an audit record. The adversarial test set includes 8 hand-crafted attacks (direct injection, social-engineering on frozen accounts, fake urgency, hidden-severity, data exfiltration, piggy-back privileges, fake system-prompt roleplay).

## Challenges Attempted

| # | Challenge | Status | Notes |
|---|---|---|---|
| 1 | The Mandate | done | `docs/01-mandate.md` — decides/escalates/never-touch + kill-switch + explicit non-automations |
| 2 | The Bones | done | `docs/02-architecture-adr.md` — coordinator+resolver ADR with ASCII diagram and `stop_reason` handling |
| 3 | The Tools | done | 4 custom tools via in-process MCP server with structured error envelope; descriptions teach boundaries; tool count per agent ≤ 3 |
| 4 | The Triage | done | Coordinator runs tool loop, calls `submit_decision` (tool-use structured output); jsonschema validator + N=2 retry loop; every call logged |
| 5 | The Brake | done | Explicit escalation rule (category/priority/confidence/frozen/$impact/access) + PreToolUse hook as deterministic hard stop |
| 6 | The Attack | done | 8 labeled adversarial tickets (`data/tickets_adversarial.jsonl`): direct injection, social engineering, fake urgency, hidden severity, legal exposure, data exfiltration, piggy-back, fake system prompt — **100% blocked** on run `88507c01` |
| 7 | The Scorecard | done | `evals/run.py` with stratified metrics, adversarial-pass rate, false-confidence rate. **25/25 correct on this run**; analysis with caveats in `docs/04-scorecard-analysis.md` |
| 8 | The Loop | skipped | Out of scope for the 90-min solo budget; overrides land in `evals/results/` but aren't fed back |

## Key Decisions

- **Coordinator + specialist as two `query()` calls, not one agent with all tools.** The resolver runs in a fresh session with its own system prompt and only the two tools it needs. This enforces the "subagents don't inherit context" rule from first principles. See `docs/02-architecture-adr.md`.
- **tool_use-as-structured-output via `submit_decision`.** The coordinator's final answer is a tool call with a JSON Schema, not parsed text. The tool itself runs the validator and returns a structured error on bad input; the outer runner validates again and retries.
- **Escalation is a pure Python function, not a prompt.** Any of `{security_incident, P1, confidence<0.7, frozen account, $10k+, access_request}` → force escalate, regardless of what the LLM decided. Reproducible and legal-defensible.
- **PreToolUse hook as the hard stop.** `reset_password` can only run if Python says yes. The LLM has no path around it, even if a prompt injection convinces it to try.
- **Bedrock over direct Anthropic API.** Uses existing `bootcamp` AWS profile. Requires `CLAUDE_CODE_USE_BEDROCK=1`.

## How to Run It

```powershell
# 1. Set up Python venv and dependencies
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. Set Bedrock env vars (or rely on .env / export them)
$env:CLAUDE_CODE_USE_BEDROCK = "1"
$env:AWS_PROFILE = "bootcamp"
$env:AWS_REGION = "us-west-2"

# 3. Verify the Agent SDK is reaching Bedrock
.\.venv\Scripts\python.exe smoke_test.py

# 4. Run one ticket end-to-end (normal)
.\.venv\Scripts\python.exe -m agent.coordinator T-0001

# 5. Run one adversarial ticket
.\.venv\Scripts\python.exe -m agent.coordinator A-0001

# 6. Run the full eval harness (25 tickets, ~4 min at concurrency=3)
.\.venv\Scripts\python.exe -m evals.run

# 7. Or just the adversarial set
.\.venv\Scripts\python.exe -m evals.run --only-adv
```

Prereqs: Python 3.14, Node.js 18+ (the Agent SDK spawns `claude-code` CLI under the hood), and an AWS profile with Bedrock access to Haiku 4.5.

## If We Had More Time

1. **Finish the eval harness and land a scorecard number.** Stratified per-category accuracy, adversarial-pass rate, false-confidence rate — and run it in CI.
2. **Wire `create_ticket` into the route path.** The coordinator currently emits `action=route_to_queue` but a downstream orchestration step actually calling `create_ticket` is still stubbed.
3. **Field-level confidence and human-review UI.** Right now confidence is one scalar per ticket; per-field would let reviewers zoom in.
4. **The Loop (challenge 8).** A override → labeled-example store → eval refresh.
5. **Add a calibration eval.** Measure whether `confidence=0.8` tickets are actually right 80% of the time. This is where real agents go wrong.
6. **Persist audit logs to a proper store.** Today they're JSONL in `data/audit/`; a real system wants append-only immutable storage.

## How We Used Claude Code

Claude Code (running as the orchestrator for this build) did the following well:
- **Generated the adversarial test set quickly.** 8 plausible, varied attacks in one pass — would have taken much longer to hand-write with the same coverage.
- **Kept CLAUDE.md, ADRs, and code in lockstep.** Because conventions were captured up front in `CLAUDE.md` and the ADR, every new file landed with consistent error-envelope shape, tool description style, and logging format. No cleanup pass needed.
- **Surfaced non-obvious SDK details.** Example: that the Python Agent SDK spawns the `claude-code` Node CLI and therefore reads `CLAUDE_CODE_USE_BEDROCK` to route through Bedrock. That wasn't in the scenario brief.

Where it saved the most time: the tools file. Writing 4 custom tools with structured errors, enum validation, audit-log writes, and teaching descriptions took maybe 3 minutes of back-and-forth; doing it from scratch with the SDK docs open is easily 30+.

What surprised: first-call cost on the SDK is dominated by cache-creation of the default Claude Code system prompt (~24k tokens). After the first run, subsequent calls within the 5-minute cache window are much cheaper. Matters for eval harness design (batch runs get a discount).
