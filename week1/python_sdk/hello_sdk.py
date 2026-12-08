import asyncio
import os

from dotenv import load_dotenv
load_dotenv()   # must run BEFORE importing the SDK, so it sees the OpenRouter settings

from claude_agent_sdk import query, ClaudeAgentOptions


async def main():
    options = ClaudeAgentOptions(
        model=os.environ["CLAUDE_MODEL"],
        max_turns=1,
    )
    async for message in query(prompt="Say hello in one short sentence.", options=options):
        print(type(message).__name__, "→", message)


asyncio.run(main())