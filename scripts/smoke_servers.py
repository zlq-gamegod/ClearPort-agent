import asyncio
import json
import os
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.sessions import Connection
from mcp import ClientSession

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

# --dead-graph：把图库地址指到一个没人监听的端口，
# 复现"Neo4j 挂了"而不必真的去停数据库。
DEAD_GRAPH = "--dead-graph" in sys.argv

Call = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


def _parse(text: str) -> dict[str, Any]:
    try:
        got = json.loads(text)
    except Exception:
        return {"ok": '"ok": true' in text, "raw": text[:200]}
    return cast(dict[str, Any], got) if isinstance(got, dict) else {}


SHOW_KEYS = ("count", "pages", "chars", "backend", "tables", "degraded", "versions")


def _line(label: str, payload: dict[str, Any], cost_ms: float) -> None:
    if payload.get("ok") is True:
        extra = "".join(f" {k}={payload[k]}" for k in SHOW_KEYS if k in payload)
        if "clause" in payload:
            c = cast(dict[str, Any], payload["clause"])
            extra += f" ver={c.get('version')} text={len(str(c.get('text')))}字"
        print(f"  {label:<44} ok   {cost_ms:7.1f}ms{extra}")
    else:
        print(f"  {label:<44} FAIL {cost_ms:7.1f}ms error={payload.get('error')}")
        print(f"  {'':<44}      hint={payload.get('hint')}")


def _caller(s: ClientSession) -> Call:
    async def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
        label = (name + "(" + ", ".join(f"{k}={v}" for k, v in args.items()) + ")")[:44]
        t0 = time.perf_counter()
        res = await s.call_tool(name, arguments=args)
        cost = (time.perf_counter() - t0) * 1000
        text = "".join(getattr(c, "text", "") for c in res.content)
        payload = _parse(text)
        _line(label, payload, cost)
        return payload

    return call


async def run_reg(s: ClientSession) -> None:
    call = _caller(s)
    print("[reg] 正常路径")
    _ = await call("list_documents", {})
    first = await call("search_regulation", {"query": "玩具涂层中铅的迁移限值是多少", "top_k": 3})
    _ = await call("search_regulation", {"query": "锂电池 UN38.3 认证", "market": "EU", "top_k": 2})
    _ = await call("search_regulation", {"query": "EN71-1 机械物理性能", "top_k": 2})
    _ = await call("diff_versions", {"doc_id": "us_21cfr_700"})

    print("\n[reg] 串一次 search → get_clause")
    clauses = cast(list[dict[str, Any]], first.get("clauses") or [])
    if clauses:
        _ = await call("get_clause", {"clause_id": clauses[0]["clause_id"]})
    us = await call("search_regulation", {"query": "colour additive specifications", "market": "US", "top_k": 5})
    for c in cast(list[dict[str, Any]], us.get("clauses") or []):
        vers = cast(list[str], c.get("versions") or [])
        if len(vers) > 1:  # 美国法规有 v2020/v2026，验 version 参数真的生效
            _ = await call("get_clause", {"clause_id": c["clause_id"], "version": vers[0]})
            break

    print("\n[reg] 错误路径（必须 ok:false + 可读 hint，不能崩）")
    _ = await call("get_clause", {"clause_id": "不存在的条款#1"})
    _ = await call("get_clause", {"clause_id": "eu_toy_safety#ANNEX II", "version": "v1999"})
    _ = await call("diff_versions", {"doc_id": "eu_不存在"})
    _ = await call("search_regulation", {"query": "   "})

    print("\n[reg] resources")
    for uri in ["reg://catalog", "reg://eu_toy_safety"]:
        t0 = time.perf_counter()
        from pydantic import AnyUrl

        res = await s.read_resource(AnyUrl(uri))
        body = "\n".join(getattr(c, "text", "") for c in res.contents)
        print(f"  {uri:<44} ok   {(time.perf_counter() - t0) * 1000:7.1f}ms {len(body)} 字")
        if uri == "reg://catalog":
            for row in body.splitlines()[:3]:
                print(f"      {row}")


async def run_doc(s: ClientSession) -> None:
    call = _caller(s)
    print("[doc] 正常路径（样本由 scripts/make_sample_pdf.py 生成）")
    _ = await call("parse_pdf", {"path": "data/samples/spec.pdf"})
    _ = await call("extract_table", {"path": "data/samples/spec.pdf", "page": 1})
    _ = await call("ocr_image", {"path": "data/samples/scan.png"})

    print("\n[doc] 错误路径 + 路径守卫")
    _ = await call("parse_pdf", {"path": ".env"})  # 密钥文件，必须被拦
    _ = await call("parse_pdf", {"path": "data/samples/不存在.pdf"})
    _ = await call("extract_table", {"path": "data/samples/spec.pdf", "page": 99})


async def run_catalog(s: ClientSession) -> None:
    call = _caller(s)
    print("[catalog] 正常路径")
    _ = await call("list_products", {})
    _ = await call("list_products", {"category": "玩具", "limit": 5})
    _ = await call("list_products", {"market": "EU", "limit": 3})
    _ = await call("get_product", {"sku": "BT-2201"})
    _ = await call("list_bom", {"sku": "BT-2201"})
    _ = await call("get_attachment_status", {"sku": "TY-0107"})
    _ = await call("get_certs_held", {"sku": "BT-2201"})
    _ = await call("search_products_by_material", {"material": "锂离子电池"})
    _ = await call("compare_products", {"sku_a": "BT-2201", "sku_b": "EL-4422"})

    print("\n[catalog] 两套材质名（规范名命中 vs 只有申报文本命中）")
    _ = await call("search_products_by_material", {"material": "锂电池"})

    print("\n[catalog] 错误路径（必须 ok:false + 可读 hint，不能崩）")
    _ = await call("get_product", {"sku": "XX-9999"})
    _ = await call("list_products", {"category": "电子"})
    _ = await call("list_products", {"market": "UK"})
    _ = await call("search_products_by_material", {"material": "铅"})
    _ = await call("get_attachment_status", {"sku": ""})


async def main() -> None:
    env = dict(os.environ)
    if DEAD_GRAPH:
        env["NEO4J_URI"] = "bolt://127.0.0.1:7699"  # 没人监听

    def conn(script: str) -> Connection:
        return cast(Connection, cast(object, {
            "command": PY,
            "transport": "stdio",
            "args": [str(ROOT / "mcp_servers" / script)],
            "cwd": str(ROOT),
            "env": env,
            # 默认读超时 5 秒。server 首次启动要建 BM25（分词缓存没命中时 10 秒+），
            # 不给足时间会报 TimeoutError，看着像 server 崩了。
            "session_kwargs": {"read_timeout_seconds": timedelta(seconds=120)},
        }))

    client = MultiServerMCPClient(
        {
            "reg": conn("reg_server.py"),
            "doc": conn("doc_server.py"),
            "catalog": conn("catalog_server.py"),
        }
    )

    for name, runner in (("reg", run_reg), ("doc", run_doc), ("catalog", run_catalog)):
        t0 = time.perf_counter()
        async with client.session(name) as s:
            listed = await s.list_tools()
            names = [t.name for t in listed.tools]
            print(f"\n=== {name}-server  握手 {(time.perf_counter() - t0) * 1000:.0f}ms  工具 {len(names)} 个：{sorted(names)}")
            await runner(s)


if __name__ == "__main__":
    asyncio.run(main())
