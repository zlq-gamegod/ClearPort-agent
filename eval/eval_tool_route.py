import json
import os
from pathlib import Path
from typing import cast
from dotenv import load_dotenv
from langchain_core.tools import BaseTool
from langchain_openai import OpenAIEmbeddings
from pydantic import SecretStr

from tools.route import ToolRouter
_=load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
api_key = os.getenv('DASHSCOPE_API_KEY')
if not api_key:
    raise RuntimeError(
        '未检测到 DASHSCOPE_API_KEY，请在 .env 文件或环境变量中配置后再运行。'
        )

base_url = os.getenv('DASHSCOPE_API_BASE_URL')
if not base_url:
    raise RuntimeError(
        '未检测到 DASHSCOPE_API_BASE_URL，请在 .env 文件或环境变量中配置后再运行。'
    )

emb = OpenAIEmbeddings(
    model=os.getenv("EMBED_MODEL", "text-embedding-v3"),
    dimensions=int(os.getenv("EMBED_DIM", "1024")),
    api_key=SecretStr(api_key),
    base_url=base_url,
    check_embedding_ctx_length=False,
    chunk_size=10,
)


def main() -> None:
    import asyncio
    import sys
    from langchain_mcp_adapters.client import MultiServerMCPClient

    async def load() -> list[BaseTool]:
        c = MultiServerMCPClient({
            n: {"command": sys.executable, "transport": "stdio",
                "args": [str(ROOT / f"mcp_servers/{n}_server.py")], "env": {}}
            for n in ("reg", "doc", "graph", "catalog", "filing")
        })
        return await c.get_tools()

    tools = asyncio.run(load())
    router = ToolRouter(tools, emb)
    cases = [cast(dict[str, object], json.loads(l))
             for l in (ROOT / "eval/tool_route_cases.jsonl").open(encoding="utf-8")]

    for k in (5, 8):
        rec: list[float] = []
        for c in cases:
            intent = cast(str, c["intent"])
            expect = cast(list[str], c["expect"])
            got = set(router.route(intent, k=k))
            exp = set(expect)
            rec.append(len(got & exp) / len(exp))
        print(f"Top-{k}: 平均召回 {sum(rec)/len(rec):.3f}  完全命中 {sum(r==1 for r in rec)}/{len(rec)}")

    full = sum(len(f"{t.name}{t.description}{t.args}") for t in tools) / 2.5   # 粗估 token
    top8 = sum(len(f"{t.name}{t.description}{t.args}") for t in tools) / len(tools) * 8 / 2.5
    print(f"注入 token 估算: 全量 {full:.0f} → Top-8 {top8:.0f}")


if __name__ == "__main__":
    main()