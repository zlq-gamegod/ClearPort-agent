"""图谱查询 server：三个参数固定的工具，不暴露裸 Cypher。"""
import json
import sys
from pathlib import Path
from typing import cast

from mcp.server.fastmcp import FastMCP
from neo4j import Driver

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

mcp = FastMCP("graph-server")


def _driver() -> Driver:
    from kb.graph import driver
    return driver


def ok(**d: object) -> str:
    return json.dumps({"ok": True, **d}, ensure_ascii=False)


def fail(m: str, h: str) -> str:
    return json.dumps({"ok": False, "error": m, "hint": h}, ensure_ascii=False)


@mcp.tool()
def query_applicable_clauses(material: str, market: str, category: str = "") -> str:
    """查询某材质在某市场适用的条款与所需认证（两跳图查询）。

    当已知材质与目标市场、需要确认"要满足哪些法规、办哪些证"时调用。
    market 用 ISO 国家码（DE/FR/US/JP），不要传国家全名。
    """
    _ = category  # 参数保留给调用方兼容，当前图查询不按品类过滤
    q = """
    MATCH (m:Material)
    WHERE m.name = $material OR $material IN coalesce(m.aliases, [])
    MATCH (m)-[:CONTAINS]->(:RestrictedSubstance)-[:RESTRICTED_BY]->(c:Clause)
    OPTIONAL MATCH (c)-[:REQUIRES_CERT]->(x:Certification)-[:VALID_IN]->(mk:Market {code: $market})
    RETURN DISTINCT c.clause_id AS clause_id, c.path AS path,
           collect(DISTINCT x.name) AS certs
    LIMIT 50
    """
    try:
        with _driver().session() as s:  # pyright: ignore[reportUnknownMemberType]
            rows = [cast(dict[str, object], r.data()) for r in s.run(q, material=material, market=market)]
        if not rows:
            return fail(f"图中无「{material} → {market}」的适用条款",
                        "材质名可能未标注，先确认 entity_map.yaml 里有该材质及其别名")
        return ok(count=len(rows), clauses=rows)
    except Exception as e:
        return fail(f"图查询失败: {e}", "检查 Neo4j 是否启动、bolt 端口 7687 是否可连")


@mcp.tool()
def impact_of_material(material: str) -> str:
    """查询某材质的全部受限物质与关联条款（不限定市场）。

    当需要评估"换这个材质会影响哪些合规项"时调用。
    """
    q = """
    MATCH (m:Material)
    WHERE m.name = $material OR $material IN coalesce(m.aliases, [])
    OPTIONAL MATCH (m)-[:CONTAINS]->(sub:RestrictedSubstance)
    OPTIONAL MATCH (sub)-[:RESTRICTED_BY]->(c:Clause)
    RETURN m.name AS material, collect(DISTINCT sub.name) AS substances,
           collect(DISTINCT c.clause_id) AS clauses
    """
    try:
        with _driver().session() as s:  # pyright: ignore[reportUnknownMemberType]
            row = s.run(q, material=material).single()
        if not row:
            return fail(f"图中无材质 {material}", "用 impact_of_material 查前先确认材质已标注")
        return ok(**cast(dict[str, object], row.data()))
    except Exception as e:
        return fail(f"图查询失败: {e}", "检查 Neo4j 连接")


@mcp.tool()
def cert_path(cert: str, market: str) -> str:
    """查询某认证在某市场是否有效、由谁签发、关联哪些条款。

    当结论提到某个认证、需要确认它在目标市场是否被承认时调用。
    """
    q = """
    MATCH (x:Certification {name: $cert})-[:VALID_IN]->(mk:Market {code: $market})
    OPTIONAL MATCH (c:Clause)-[:REQUIRES_CERT]->(x)
    RETURN x.name AS cert, x.issuer AS issuer, mk.code AS market,
           collect(DISTINCT c.clause_id) AS clauses
    """
    try:
        with _driver().session() as s:  # pyright: ignore[reportUnknownMemberType]
            row = s.run(q, cert=cert, market=market).single()
        if not row:
            return fail(f"{cert} 在 {market} 无有效记录",
                        "该认证可能不适用于此市场，或需通过 catalog 确认商品实际持有的证书")
        return ok(**cast(dict[str, object], row.data()))
    except Exception as e:
        return fail(f"图查询失败: {e}", "检查 Neo4j 连接")


if __name__ == "__main__":
    mcp.run(transport="stdio")