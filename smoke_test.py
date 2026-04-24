import asyncio
from claude_agent_sdk import query, ClaudeAgentOptions

async def main():
    options = ClaudeAgentOptions(
        model="us.anthropic.claude-haiku-4-5-20251001-v1:0",
        system_prompt="You are a smoke test. Reply with exactly: SMOKE TEST OK",
        max_turns=1,
    )
    async for msg in query(prompt="go", options=options):
        print(type(msg).__name__, msg)

asyncio.run(main())
