
import asyncio
import os
import sys
import time
from pathlib import Path
from typing import cast

from langchain_mcp_adapters.client import MultiServerMCPClient

ROOT = Path(__file__).resolve().parent
SERVER_SCRIPT = ROOT / "ping_server.py"


async def main() -> None:
    print(f"客户端 PID: {os.getpid()}")
    client = MultiServerMCPClient(
        {
             "ping": {
                "transport": "stdio",
                "command": sys.executable,
                "args": [str(SERVER_SCRIPT)],
                "cwd": str(ROOT),
            }
        }
    )
    tools = await client.get_tools()
    print(f"工具数: {len(tools)}  名称: {[t.name for t in tools]}")

    t0 = time.perf_counter()
    raw = cast(object, await tools[0].ainvoke({}))
    cost = (time.perf_counter() - t0) * 1000
    print(f"结果: {raw}")
    print(f"单次耗时: {cost:.1f} ms")


if __name__ == "__main__":
    asyncio.run(main())
