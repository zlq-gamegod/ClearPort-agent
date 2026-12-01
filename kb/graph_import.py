"""D4 图谱导入：先校数据，再写库。

和 kb/graph.py 的分工：
    kb/graph.py         driver + 约束
    kb/graph_import.py  展开 yaml → 校验引用 → 批量写库 → 验收

用法：
    python -m kb.graph_import --dry-run     只展开、不连库（不需要 Neo4j 也能跑）
    python -m kb.graph_import --init-schema 只建约束和索引
    python -m kb.graph_import               建约束 → 导入 → 验收

为什么要把"展开"和"写库"分开：

    Cypher 里 MATCH 匹配不到时，后面的 MERGE 什么都不做，而且不报错。
    也就是说 yaml 里写错一个 clause_id，那条边就消失了，脚本照样打印"导入完成"。
    这种错要到 D10 从商品走到条款返回空才暴露，而那时你已经在怀疑检索了。

    所以 expand() 是纯函数：先把 yaml 展开成一份内存里的节点/边清单，
    对着 clauses.jsonl 校验每个引用，缺什么全列出来。校完再写库。
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from kb.graph_model import (
    EDGES,
    NODE_KEYS,
    NODE_UNIQUE,
    constraint_statements,
    drop_legacy_statements,
    index_statements,
)

ROOT = Path(__file__).resolve().parent.parent
CLAUSES_PATH = ROOT / "data/split/clauses.jsonl"
ENTITY_MAP_PATH = ROOT / "data/entity_map.yaml"
TAXONOMY_PATH = ROOT / "data/taxonomy.yaml"

BATCH = 500


# ---------------------------------------------------------------- 启发式规则

# doc_id 前缀 -> 辖区。法规按辖区存，商品按国家卖，这一层负责对上。
JURISDICTION_BY_PREFIX: tuple[tuple[str, str], ...] = (
    ("eu_", "EU"),
    ("us_", "US"),
    ("jp_", "JP"),
)

# doc_id 关键词 -> 品类中文名。
# 这是启发式，不是标注：只影响 Clause-[:APPLIES_TO]->Category 这条边，
# 判断错了不会让查询报错，只会让按品类过滤时多一条或少一条。宁可漏，不要错。
CATEGORY_HINTS: tuple[tuple[str, str], ...] = (
    ("cosmetic", "化妆品"),
    ("toy", "玩具"),
    ("textile", "纺织品"),
    ("fcm", "食品接触材料"),
    ("food", "食品接触材料"),
    ("rohs", "便携式电子"),
    ("weee", "便携式电子"),
    ("battery", "便携式电子"),
    ("47cfr_18", "便携式电子"),
    ("47cfr_15", "便携式电子"),
)


def _jurisdiction(doc_id: str) -> str | None:
    for prefix, code in JURISDICTION_BY_PREFIX:
        if doc_id.startswith(prefix):
            return code
    return None


def _category_of(doc_id: str) -> str | None:
    for key, name in CATEGORY_HINTS:
        if key in doc_id:
            return name
    return None


# ---------------------------------------------------------------- 装载


def load_clauses() -> list[dict]:
    """返回全部行，不去重。

    不能按 clause_id 塞进 dict：同一部法规的两个版本 clause_id 相同，
    dict 会在装载阶段就把 8958 行塌成 6726 条，而 node 级去重是数据库该做的事
    （靠 (clause_id, version) 复合唯一键）。这里提前去重，等于把版本信息悄悄删了。
    """
    rows: list[dict] = []
    with CLAUSES_PATH.open(encoding="utf-8") as f:
        for line in f:
            rows.append(json.loads(line))
    return rows


def load_entity_map() -> dict:
    return yaml.safe_load(ENTITY_MAP_PATH.read_text(encoding="utf-8"))


def load_taxonomy() -> dict:
    return yaml.safe_load(TAXONOMY_PATH.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 展开（纯函数）


@dataclass
class ImportPlan:
    """内存里的导入计划。写库前你可以把它打成 JSON 看一遍。"""

    nodes: dict[str, dict[object, dict]] = field(default_factory=dict)  # label -> ident -> props
    edges: dict[str, list[dict]] = field(default_factory=dict)          # rel -> [{src,dst,props}]
    missing: list[str] = field(default_factory=list)                    # 硬错误：引用不存在
    warnings: list[str] = field(default_factory=list)                   # 软问题：能导但要知道

    def add_node(self, label: str, key: str, **props) -> None:
        bucket = self.nodes.setdefault(label, {})
        # 复合唯一键的标签（现在只有 Clause）不能用逻辑键当字典键，
        # 否则同一条款的两个版本会在内存里先被合并掉，写库前就丢了。
        uniq = NODE_UNIQUE[label]
        if len(uniq) == 1:
            ident: object = key
        else:
            ident = tuple(key if k == NODE_KEYS[label] else props.get(k) for k in uniq)
        bucket.setdefault(ident, {"key": key, "props": {}})
        bucket[ident]["props"].update(props)

    def add_edge(self, rel: str, src: str, dst: str, **props) -> None:
        self.edges.setdefault(rel, []).append({"src": src, "dst": dst, "props": props})

    def node_counts(self) -> dict[str, int]:
        return {label: len(v) for label, v in sorted(self.nodes.items())}

    def edge_counts(self) -> dict[str, int]:
        return {rel: len(v) for rel, v in sorted(self.edges.items())}


def _categories(emap: dict) -> list[dict]:
    """categories 在 yaml 里是 list，兼容一下只写名字的简写。"""
    out = []
    for c in emap.get("categories") or []:
        out.append({"name": c} if isinstance(c, str) else c)
    return out


def expand(emap: dict, clause_rows: list[dict], taxonomy: dict) -> ImportPlan:
    plan = ImportPlan()
    known_ids = {r["clause_id"] for r in clause_rows}

    # ---- 市场：只保留 entity_map 关心的 4 个。
    #      taxonomy 里 EU 有 6 个国家，但商品只报 DE/FR，建太多会让 VALID_IN 边虚胖。
    wanted_markets = set(emap.get("markets") or [])
    for code in sorted(wanted_markets):
        plan.add_node("Market", code)

    # ---- 品类：名称用中文（和 products.json 一致），code 用英文（和 taxonomy 一致）
    cat_code_by_name = {v: k for k, v in (taxonomy.get("categories") or {}).items()}
    declared: set[str] = set()
    for cat in _categories(emap):
        name = cat["name"]
        declared.add(name)
        if name not in cat_code_by_name:
            plan.warnings.append(f"品类 {name} 不在 taxonomy.yaml 里，D5 按 code 过滤会对不上")
        plan.add_node("Category", name, code=cat.get("code") or cat_code_by_name.get(name))

    # ---- 物质：先建全集，才有 cas_no
    defined_substances: dict[str, dict] = {}
    for sub in emap.get("substances") or []:
        defined_substances[sub["name"]] = sub
        plan.add_node(
            "RestrictedSubstance",
            sub["name"],
            cas_no=sub.get("cas_no"),
            aliases=sub.get("aliases") or [],
        )

    # ---- 材料
    for mat in emap.get("materials") or []:
        name = mat["name"]
        category = mat.get("category")
        contains = list(mat.get("contains") or [])

        plan.add_node("Material", name, aliases=mat.get("aliases") or [])
        if category is None:
            plan.warnings.append(f"材料 {name} 没有 category，HAS_MATERIAL 边会缺")
        elif category not in declared:
            plan.missing.append(f"材料 {name} 的品类 {category} 不在 categories 里")
        else:
            plan.add_edge("HAS_MATERIAL", category, name)

        for sub_name in contains:
            if sub_name not in defined_substances:
                plan.missing.append(f"材料 {name} 的 contains 引用了未定义物质 {sub_name}")
                continue
            plan.add_edge("CONTAINS", name, sub_name)

        # 物质 -> 条款（限量）
        for rb in mat.get("restricted_by") or []:
            cid = rb["clause_id"]
            sub_name = rb["substance"]
            # disabled: 引用的法规还没采集。跳过但保留在 yaml 里，
            # 比注释掉好——补采集之后删一个字段就能恢复，不用翻历史。
            if rb.get("disabled"):
                plan.warnings.append(f"{name} 的引用 {cid} 标记为 disabled，已跳过")
                continue
            if cid not in known_ids:
                plan.missing.append(f"{name} 的 restricted_by 引用了不存在的条款 {cid}")
                continue
            if sub_name not in defined_substances:
                plan.missing.append(f"{name} 的 restricted_by 引用了未定义物质 {sub_name}")
                continue
            # 这个物质没在 contains 里声明过，说明 yaml 只写了"受限于"没写"含有"。
            # 四跳第一跳要靠 CONTAINS，所以补上；但要提示，因为这等于推断了一个事实。
            if sub_name not in contains:
                plan.warnings.append(
                    f"{name} 的 restricted_by 提到 {sub_name}，但 contains 里没有，已补 CONTAINS 边"
                )
                contains.append(sub_name)
                plan.add_edge("CONTAINS", name, sub_name)
            plan.add_edge(
                "RESTRICTED_BY",
                sub_name,
                cid,
                limit=rb.get("limit") or "",
                basis=rb.get("basis") or "",
            )

        # 材料 -> 认证（事实层：这个材质实际需要什么认证）
        for cert in mat.get("requires_cert") or []:
            plan.add_edge("REQUIRES_CERT", name, cert["name"], requirement="practical")

    # ---- 认证节点 + 认证 -> 市场 + 法源条款 -> 认证
    for cert in emap.get("certifications") or []:
        cert_name = cert["name"]
        plan.add_node(
            "Certification",
            cert_name,
            issuer=cert.get("issuer") or "",
            mandatory=bool(cert.get("mandatory", True)),
        )
        for code in cert.get("markets") or []:
            if code not in wanted_markets:
                plan.warnings.append(f"认证 {cert_name} 的市场 {code} 不在 markets 列表里")
                continue
            plan.add_edge("VALID_IN", cert_name, code)

        # 法源边：哪条条款规定了这项认证（四跳查询的第 3 跳）
        req_by = cert.get("required_by_clause")
        if req_by:
            if req_by in known_ids:
                plan.add_edge("REQUIRES_CERT", req_by, cert_name, requirement="legal")
            else:
                plan.missing.append(f"认证 {cert_name} 的 required_by_clause 不存在：{req_by}")

    # ---- 条款节点 + 条款 -> 市场 / 条款 -> 品类
    market_by_jur = taxonomy.get("markets") or {}
    for row in clause_rows:
        cid = row["clause_id"]
        plan.add_node(
            "Clause",
            cid,
            doc_id=row["doc_id"],
            path=row.get("path") or "",
            text=row.get("text") or "",
            version=row.get("version") or "",
            effective_from=row.get("effective_from") or "",
        )
        jur = _jurisdiction(row["doc_id"])
        if jur is None:
            plan.warnings.append(f"{row['doc_id']} 的辖区无法识别，Clause-VALID_IN-Market 缺失")
        else:
            for code in market_by_jur.get(jur, []):
                if code in wanted_markets:
                    plan.add_edge("VALID_IN", cid, code, in_force_from=row.get("effective_from"))

        cat_name = _category_of(row["doc_id"])
        if cat_name and cat_name in declared:
            plan.add_edge("APPLIES_TO", cid, cat_name)

    return plan


# ---------------------------------------------------------------- 报告


def report(plan: ImportPlan) -> str:
    lines = ["节点："]
    for label, n in plan.node_counts().items():
        lines.append(f"  {label:22} {n:6}")
    lines.append("边：")
    for rel, n in plan.edge_counts().items():
        lines.append(f"  {rel:22} {n:6}")

    if plan.missing:
        lines.append("")
        lines.append(f"硬错误 {len(plan.missing)} 条（这些边会静默消失，所以导入前必须修）：")
        for m in plan.missing[:20]:
            lines.append("  - " + m)
        if len(plan.missing) > 20:
            lines.append(f"  …… 还有 {len(plan.missing) - 20} 条")

    if plan.warnings:
        lines.append("")
        lines.append(f"提示 {len(plan.warnings)} 条：")
        for w in plan.warnings[:8]:
            lines.append("  · " + w)
        if len(plan.warnings) > 8:
            lines.append(f"  …… 还有 {len(plan.warnings) - 8} 条")
    return "\n".join(lines)


# ---------------------------------------------------------------- 写库


def get_driver():
    """延迟 import：--dry-run 时完全不需要 neo4j 驱动。"""
    from neo4j import GraphDatabase

    return GraphDatabase.driver(
        os.environ.get("NEO4J_URI") or "bolt://localhost:7687",
        auth=(
            os.environ.get("NEO4J_USER") or "neo4j",
            os.environ.get("NEO4J_PASSWORD") or "clearport123",
        ),
    )


def init_schema(driver) -> None:
    with driver.session() as s:
        # 先删过期的单键约束，否则两版条款进不来
        for stmt in drop_legacy_statements():
            s.run(stmt).consume()
        for stmt in constraint_statements() + index_statements():
            s.run(stmt).consume()


def _merge_pattern(label: str) -> str:
    """按唯一约束生成 MERGE 的键模式。

    逻辑键从 r.key 取（add_node 的第二个参数），其余复合键从 r.props 取。
    两者不能混：逻辑键不在 props 里，写成 r.props.clause_id 会是 null，
    Neo4j 直接报 "Cannot merge ... null property value"。
    """
    parts = []
    for k in NODE_UNIQUE[label]:
        parts.append(f"{k}: r.key" if k == NODE_KEYS[label] else f"{k}: r.props.{k}")
    return "{" + ", ".join(parts) + "}"


def _write_nodes(driver, label: str, rows: list[dict]) -> None:
    cypher = f"UNWIND $rows AS r MERGE (n:{label} {_merge_pattern(label)}) SET n += r.props"
    with driver.session() as s:
        for i in range(0, len(rows), BATCH):
            s.run(cypher, rows=rows[i : i + BATCH]).consume()


def _key_owner(key: str) -> str:
    """靠唯一键的形状反推它属于哪个标签。

    只在导入时用一次，道理是：唯一键的设计本身就是要可区分。
    clause_id 一定带 #，Market 一定是两位大写国家码，其余是名字。
    """
    if "#" in key:
        return "Clause"
    if len(key) == 2 and key.isupper():
        return "Market"
    return "OTHER"


def _write_edges(driver, rel: str, rows: list[dict]) -> None:
    # 同一关系类型可能有两种端点（REQUIRES_CERT、VALID_IN），按端点分别写。
    targets = [(src, dst) for src, r, dst in EDGES if r == rel]
    with driver.session() as s:
        for src_label, dst_label in targets:
            src_key, dst_key = NODE_KEYS[src_label], NODE_KEYS[dst_label]
            subset = [
                r for r in rows
                if _key_owner(r["src"]) in (src_label, "OTHER")
                and _key_owner(r["dst"]) in (dst_label, "OTHER")
            ]
            if not subset:
                continue
            cypher = (
                f"UNWIND $rows AS r "
                f"MATCH (a:{src_label} {{{src_key}: r.src}}) "
                f"MATCH (b:{dst_label} {{{dst_key}: r.dst}}) "
                f"MERGE (a)-[e:{rel}]->(b) "
                f"SET e += r.props"
            )
            created = 0
            for i in range(0, len(subset), BATCH):
                result = s.run(cypher, rows=subset[i : i + BATCH]).consume()
                created += result.counters.relationships_created
            # 匹配不到的行会被静默丢掉，只能靠计数差反推
            if created == 0 and subset:
                print(f"    [注意] {rel} ({src_label}->{dst_label}) 没有新建任何边")


def import_all(driver, plan: ImportPlan) -> None:
    for label, bucket in plan.nodes.items():
        _write_nodes(driver, label, list(bucket.values()))
        print(f"  节点 {label:22} {len(bucket):6}")

    for rel, rows in plan.edges.items():
        _write_edges(driver, rel, rows)
        print(f"  边   {rel:22} {len(rows):6}")

    # 版本链：同一个 clause_id 的不同 version 串起来。
    #
    # 不能按 (doc_id, path) 分组：现在 76% 的条款 path 是 'root'，
    # 那样会把同一部法规几百个无关条款串成一条假版本链。
    # 按 clause_id 分组才是对的——同 id 就意味着"同一个逻辑条款"，
    # 不同 version 才构成新旧关系。排序用 effective_from 倒序。
    cypher = """
    MATCH (c:Clause)
    WITH c.clause_id AS cid, c
    ORDER BY c.effective_from DESC, c.version DESC
    WITH cid, collect(c) AS cs
    WHERE size(cs) > 1
    UNWIND range(0, size(cs)-2) AS i
    WITH cs[i] AS newer, cs[i+1] AS older
    MERGE (newer)-[e:SUPERSEDES]->(older)
    SET e.from_version = newer.version, e.to_version = older.version
    """
    with driver.session() as s:
        summary = s.run(cypher).consume()
    print(f"  边   SUPERSEDES（版本链）  {summary.counters.relationships_created}")


# ---------------------------------------------------------------- 验收


def _operators(plan: dict, acc: list[str] | None = None) -> list[str]:
    acc = acc if acc is not None else []
    acc.append(plan.get("operatorType", "?"))
    for child in plan.get("children") or []:
        _operators(child, acc)
    return acc


def verify(driver) -> bool:
    ok = True
    with driver.session() as s:
        print("\n[1] 节点规模")
        dist = {r["label"]: r["n"] for r in s.run(
            "MATCH (n) RETURN labels(n)[0] AS label, count(*) AS n ORDER BY n DESC"
        )}
        for label, n in dist.items():
            print(f"    {label:22} {n:6}")
        for label in NODE_KEYS:
            if label not in dist:
                print(f"    [缺失] {label}")
                ok = False

        print("\n[2] 三跳：锂离子电池 -> 物质 -> 条款")
        rows = list(s.run("""
            MATCH (m:Material {name:'锂离子电池'})-[:CONTAINS]->(sub:RestrictedSubstance)
                  -[:RESTRICTED_BY]->(c:Clause)
            RETURN sub.name AS substance, c.clause_id AS clause LIMIT 8
        """))
        for r in rows:
            print(f"    {r['substance']} -> {r['clause']}")
        if not rows:
            print("    空。检查 restricted_by 的 clause_id 是否存在于 clauses.jsonl")
            ok = False

        print("\n[3] 四跳：再接到认证和市场")
        rows = list(s.run("""
            MATCH (m:Material {name:'锂离子电池'})-[:CONTAINS]->(:RestrictedSubstance)
                  -[:RESTRICTED_BY]->(c:Clause)-[:REQUIRES_CERT]->(x:Certification)
                  -[:VALID_IN]->(mk:Market {code:'DE'})
            RETURN c.clause_id AS clause, x.name AS cert, mk.code AS market LIMIT 5
        """))
        if rows:
            for r in rows:
                print(f"    {r['clause']} -> {r['cert']} -> {r['market']}")
        else:
            print("    空。第 3 跳要「条款规定了某认证」，即 certification.required_by_clause")
            ok = False

        print("\n[4] 版本链")
        n = s.run("MATCH (:Clause)-[e:SUPERSEDES]->(:Clause) RETURN count(e) AS n").single()["n"]
        print(f"    SUPERSEDES = {n}")

        print("\n[5] 执行计划")
        plan = s.run("""
            EXPLAIN MATCH (m:Material {name:'锂离子电池'})-[:CONTAINS]->(sub:RestrictedSubstance)
                    RETURN count(sub)
        """).consume()
        ops = _operators(plan.plan)
        print(f"    算子：{ops}")
        if "AllNodesScan" in ops:
            print("    [警告] 出现 AllNodesScan，Material.name 的唯一约束可能没建成")
            ok = False
    return ok


# ---------------------------------------------------------------- 入口


def main() -> int:
    ap = argparse.ArgumentParser(description="D4 图谱导入")
    ap.add_argument("--dry-run", action="store_true", help="只展开不写库，不需要 Neo4j")
    ap.add_argument("--init-schema", action="store_true", help="只建约束和索引")
    ap.add_argument("--skip-verify", action="store_true", help="导入后不跑验收")
    args = ap.parse_args()

    print("装载数据……")
    clause_rows = load_clauses()
    emap = load_entity_map()
    taxonomy = load_taxonomy()
    print(
        f"  clauses {len(clause_rows)} 行 / "
        f"{len({r['clause_id'] for r in clause_rows})} 个 clause_id，"
        f"材料 {len(emap.get('materials') or [])} 个"
    )

    plan = expand(emap, clause_rows, taxonomy)
    print()
    print(report(plan))

    if plan.missing:
        print()
        print(f"导入中止：{len(plan.missing)} 条引用不存在。")
        print("这些边一旦 MERGE 会静默消失，所以不往下走。")
        return 2

    if args.dry_run:
        print()
        print("dry-run 结束，没有写库。")
        return 0

    driver = get_driver()
    try:
        driver.verify_connectivity()
    except Exception as e:
        print(f"\n连不上 Neo4j：{e}")
        print("先起服务（或改 .env 的 NEO4J_URI），再用 --dry-run 继续离线验证。")
        return 3

    init_schema(driver)
    print("\n约束和索引已就绪。")
    if args.init_schema:
        driver.close()
        return 0

    print("\n写入：")
    import_all(driver, plan)
    if not args.skip_verify:
        print("\n验收：")
        ok = verify(driver)
        driver.close()
        return 0 if ok else 1
    driver.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
