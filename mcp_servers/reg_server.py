"""法规检索 server：4 个工具 + 2 个 resource。"""
import json
import sys
from pathlib import Path
from typing import cast

from mcp.server.fastmcp import FastMCP

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kb.retriever import HybridRetriever

Row = dict[str, object]  # 单条条款

mcp = FastMCP("reg-server")

_r = HybridRetriever()

# clause_id -> 该 id 的所有版本（美国法规 v2020/v2026 共用同一个 clause_id，
# 所以这里必须存 list；存单条会随机留下其中一个版本）
_BY_ID: dict[str, list[Row]] = {}
_BY_DOC: dict[str, list[Row]] = {}
for _row in _r.rows:
    _BY_ID.setdefault(str(_row.get("clause_id") or ""), []).append(_row)
    _BY_DOC.setdefault(str(_row.get("doc_id") or ""), []).append(_row)

# 单条工具返回的正文上限；整篇资源的上限。
# 资源不限会一次吐十几万字，把调用方上下文直接撑爆。
MAX_TEXT = 8000
MAX_RESOURCE = 60000

_meta_cache: dict[str, dict[str, object]] | None = None


def s(row: Row, key: str) -> str:
    """安全取字符串字段，避免 object 直接参与字符串操作。"""
    v = row.get(key)
    return v if isinstance(v, str) else ""


def versions_of(rows: list[Row]) -> list[str]:
    """同一 clause_id / doc 的所有版本，按字符串升序（v2020 < v2026）。"""
    return sorted({s(r, "version") for r in rows if s(r, "version")})


def latest(rows: list[Row]) -> Row:
    """取最新版本那条。不能靠 rows[-1]——顺序由文件行序决定，不保证递增。"""
    return max(rows, key=lambda r: s(r, "version"))


def metas() -> dict[str, dict[str, object]]:
    """doc_id -> meta.json 内容，懒加载一次。"""
    global _meta_cache
    if _meta_cache is None:
        _meta_cache = {}
        for p in (ROOT / "data" / "regs").rglob("meta.json"):
            try:
                m = cast(object, json.loads(p.read_text(encoding="utf-8")))
            except Exception:
                continue
            if isinstance(m, dict):
                meta = cast(dict[str, object], m)
                doc_id = meta.get("id")
                _meta_cache[str(doc_id) if isinstance(doc_id, str) else p.parent.name] = meta
    return _meta_cache


def ok(**d: object) -> str:
    return json.dumps({"ok": True, **d}, ensure_ascii=False)


def fail(msg: str, hint: str) -> str:
    return json.dumps({"ok": False, "error": msg, "hint": hint}, ensure_ascii=False)


# 静态资源必须注册在模板之前：reg://{doc_id} 会把 "catalog" 也当 doc_id 吃掉。
@mcp.resource("reg://catalog")
def catalog() -> str:
    """已采集法规目录（doc_id / 市场 / 版本 / 条款数 / 标题）。"""
    lines = [f"{len(_BY_DOC)} 部法规", "doc_id | market | versions | clauses | title"]
    for doc in sorted(_BY_DOC):
        m = metas().get(doc, {})
        lines.append(
            f"{doc} | {m.get('market') or '?'} | {','.join(versions_of(_BY_DOC[doc]))} "
            + f"| {len(_BY_DOC[doc])} | {m.get('title') or ''}"
        )
    return "\n".join(lines)


@mcp.resource("reg://{doc_id}")
def regulation_text(doc_id: str) -> str:
    """返回该法规所有条款拼接后的原文（只读资源）。"""
    rows = _BY_DOC.get(doc_id)
    if not rows:
        return f"未找到法规 {doc_id}；可用 doc_id 见 reg://catalog"
    rows = sorted(rows, key=lambda r: s(r, "path"))
    body = "\n\n".join(f"[{s(r, 'clause_id')}] ({s(r, 'version')})\n{s(r, 'text')}" for r in rows)
    if len(body) > MAX_RESOURCE:
        return body[:MAX_RESOURCE] + f"\n…（已截断，全文 {len(body)} 字；用 get_clause 取指定条款）"
    return body


@mcp.tool()
def list_documents(market: str = "") -> str:
    out: list[dict[str, object]] = []
    for doc in sorted(_BY_DOC):
        m = metas().get(doc, {})
        mk = str(m.get("market") or "")
        if market.strip() and market.strip().upper() != mk.upper():
            continue
        out.append({
            "doc_id": doc,
            "title": str(m.get("title") or ""),
            "market": mk,
            "category": str(m.get("category") or ""),
            "versions": versions_of(_BY_DOC[doc]),
            "clauses": len(_BY_DOC[doc]),
        })
    if not out:
        return fail(f"没有 market={market} 的法规", "去掉 market 参数再调一次，或换 EU / US / JP")
    return ok(count=len(out), documents=out)


@mcp.tool()
def search_regulation(query: str, market: str = "", top_k: int = 5) -> str:
    """按自然语言或条款编号检索法规条款。

    当需要查找"某类商品/材质在某市场受什么限制"时调用。
    返回 clause_id、层级路径、正文片段与可用版本，clause_id 可直接传给 get_clause。
    """
    q = query.strip()
    if not q:
        # 空查询在 BM25/向量里都会返回"随便几条"，模型会当成依据写进结论。
        return fail("query 为空", "传入用户原话，例如「玩具涂层中铅的迁移限值」；不要用空白字符占位")
    k = max(1, min(int(top_k), 20))

    try:
        # 带市场过滤时多召回一倍，避免过滤后剩不下几条
        ids = _r.search(q, top_k=k * 2 if market.strip() else k)
        rows: list[Row] = []
        for i in ids:
            vers = _BY_ID.get(i)
            if vers:
                rows.append(latest(vers))
        if market.strip():
            rows = [r for r in rows if market.strip().upper() in s(r, "doc_id").upper()]
        if not rows:
            if market.strip():
                return fail(
                    f"在 market={market} 下未检索到条款",
                    "可能是该市场没采集这类法规——先调 list_documents 看已有法规，再决定是否去掉 market 重试",
                )
            return fail("未检索到条款", "换用更具体的材质名或法规编号重试；仍为空说明语料未覆盖")
    except Exception as e:
        return fail(f"检索异常: {type(e).__name__}: {e}",
                    "检查 Chroma（data/chroma）与 embedding 服务是否可用")

    payload: dict[str, object] = {
        "count": len(rows[:k]),
        "clauses": [
            {
                "clause_id": s(r, "clause_id"),
                "path": s(r, "path"),
                "version": s(r, "version"),
                "versions": versions_of(_BY_ID.get(s(r, "clause_id"), [])),
                "text": s(r, "text")[:600],
            }
            for r in rows[:k]
        ],
    }
    # 图通道挂了要显式告知，不能靠"结果变少"让上层猜
    if _r.last_graph_error:
        payload["degraded"] = ["graph"]
    return ok(**payload)


@mcp.tool()
def get_clause(clause_id: str, version: str = "") -> str:
    """按 clause_id 取完整条款原文。

    当 search_regulation 返回了候选条款、需要读完整条文精确判定时调用。
    clause_id 必须原样传入，不要自己拼接。version 留空取最新版。
    """
    rows = _BY_ID.get(clause_id)
    if not rows:
        return fail(f"clause_id 不存在: {clause_id}",
                    "先调 search_regulation 获取合法 clause_id，不要凭记忆构造，也不要截断 '#' 后面的部分")
    vers = versions_of(rows)
    if version.strip():
        hit = [r for r in rows if s(r, "version") == version.strip()]
        if not hit:
            # 静默忽略 version 会让调用方以为拿到了旧版，实际给的是最新版
            return fail(f"版本不存在: {clause_id} 没有 {version}",
                        f"可用版本: {', '.join(vers)}。不传 version 则返回最新版")
        row = hit[0]
    else:
        row = latest(rows)
    text = s(row, "text")
    return ok(clause={**row, "text": text[:MAX_TEXT]}, truncated=len(text) > MAX_TEXT, versions=vers)


@mcp.tool()
def diff_versions(doc_id: str) -> str:
    """列出同一法规的所有版本，并给出相邻版本间的条款差异摘要。

    当需要判断"历史结论是否因法规修订而过期"时调用。
    """
    rows = _BY_DOC.get(doc_id)
    if not rows:
        return fail(f"未找到法规 {doc_id}",
                    "调 list_documents 查可用 doc_id；不要凭记忆构造（如 eu_reach_annex17 并不存在）")
    vers = versions_of(rows)
    if len(vers) < 2:
        return fail(f"{doc_id} 只有一个版本: {vers[0] if vers else '未知'}",
                    "该法规无修订记录，结论无需跨版本校验；可换有多版本的法规则对比（如 us_21cfr_700）")

    paths = {v: {s(r, "path") for r in rows if s(r, "version") == v} for v in vers}
    changes: list[dict[str, object]] = []
    for a, b in zip(vers, vers[1:]):
        changes.append({
            "from": a, "to": b,
            "added": sorted(paths[b] - paths[a])[:20],
            "removed": sorted(paths[a] - paths[b])[:20],
        })
    return ok(doc_id=doc_id, versions=vers, changes=changes)


if __name__ == "__main__":
    mcp.run(transport="stdio")
