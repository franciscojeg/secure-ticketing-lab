"""Exercise MCP over stdio without requiring a third-party AI account."""
import asyncio
import os
import sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    env = {k: os.environ[k] for k in ("LAB_API_URL", "LAB_ID_TOKEN")}
    params = StdioServerParameters(command=sys.executable, args=[str(Path(__file__).with_name("mcp_server.py"))], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {t.name for t in tools.tools}
            assert names == {"list_seats", "queue_status"}, names
            for name in sorted(names):
                result = await session.call_tool(name, {})
                print(name, result.model_dump_json(indent=2))
                assert not result.isError
                for part in result.content:
                    if part.type == "text":
                        import json
                        data = json.loads(part.text)
                        assert "error" not in data, data
            print("PASS: MCP read-only tool smoke test.")

if __name__ == "__main__":
    asyncio.run(main())
