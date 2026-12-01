import asyncio
import sys
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parent.parent


async def main() -> None:
    server = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).with_name("ping_server.py")
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(server)],
        cwd=str(server.parent if server.is_file() else ROOT),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            _ = await session.initialize()
            tools = await session.list_tools()
            print(f"server={server.name} tools={[t.name for t in tools.tools]}")


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    asyncio.run(main())
