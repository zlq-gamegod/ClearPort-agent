"""轻量法规检索 MCP server：基于本地 Chroma + clauses.jsonl，只读。"""
import json
import sys
from pathlib import Path
from typing import cast

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_ = load_dotenv(ROOT / ".env")

from kb.retriever import HybridRetriever  # noqa: E402

mcp = FastMCP("reg-server")
_r: HybridRetriever | None = None


def ok(**data: object) -> str:
    return json.dumps({"ok": True, **data}, ensure_ascii=False)


def fail(msg: str, hint: str) -> str:
    return json.dumps({"ok": False, "error": msg, "hint": hint}, ensure_ascii=False)


def _retriever() -> HybridRetriever:
    global _r
    if _r is None:
        _r = HybridRetriever(use_graph=False)
    return _r


def _load_rows() -> list[dict[str, object]]:
    path = ROOT / "data" / "split" / "clauses.jsonl"
    out: list[dict[str, object]] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            row = cast(object, json.loads(line))
            if isinstance(row, dict):
                out.append(cast(dict[str, object], row))
    return out


@mcp.tool()
def search_regulation(query: str, market: str = "", top_k: int = 5) -> str:
    """按语义检索法规条款。market 可留空；返回 clause_id 与相似度。"""
    if not query.strip():
        return fail("query 不能为空", "传入要检索的法规问题，例如：玩具中铅含量限值是多少")
    try:
        hits = _retriever().search(query, top_k=top_k)
    except Exception as e:
        return fail(f"检索失败：{e}", "确认 data/split/clauses.jsonl 与 .env 配置是否就绪")
    if market:
        prefix = market.strip().lower()
        hits = [h for h in hits if h.startswith(prefix)]
    return ok(query=query, count=len(hits), hits=hits)


@mcp.tool()
def get_clause_by_doc(doc_id: str) -> str:
    """按 doc_id 取该法规的条款列表（含版本）。"""
    if not doc_id.strip():
        return fail("doc_id 不能为空", "先从 search_regulation 结果里拿 clause_id 对应的 doc_id")
    try:
        rows = _load_rows()
    except Exception as e:
        return fail(f"读取条款失败：{e}", "确认 data/split/clauses.jsonl 是否存在")
    matches = [r for r in rows if str(r.get("doc_id") or "") == doc_id.strip()]
    if not matches:
        return fail(f"未找到 doc_id={doc_id}", "用 list 工具确认有哪些 doc_id")
    return ok(doc_id=doc_id, count=len(matches), clauses=matches[:20])


if __name__ == "__main__":
    mcp.run(transport="stdio")
