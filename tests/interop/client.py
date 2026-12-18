import asyncio
import json
import os

from mcp import ClientSession, StdioServerParameters, stdio_client


async def main():
    for name, case in json.loads(os.environ["CASES"]).items():
        opts = StdioServerParameters(command=case["command"], args=case["args"], env=dict(os.environ))
        async with stdio_client(opts) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert case["name"] in {t.name for t in tools.tools}
                result = await session.call_tool(case["name"], case["input"])
                assert not result.is_error and result.content, name
                print("PASS Python SDK", name, flush=True)


asyncio.run(main())
