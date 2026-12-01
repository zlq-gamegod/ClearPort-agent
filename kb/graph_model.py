"""D4 图数据模型：唯一定义源。

这个文件只回答"模型是什么"，不回答"怎么导"。它不连数据库、import 时没有任何副作用，
所以导入脚本、校验脚本、查询代码都可以放心引用它，保证定义只有一处。

改模型之前先读这三条纪律：

1. 唯一键必须来自源数据，不能用自增 id。
   用自增 id，重跑一次导入就多一整套节点，MERGE 也救不了。

2. 限量类属性放边上，不放节点。
   铅在 RoHS 是 0.1%，在玩具涂层是 90ppm，在 LFGB 是 0.1mg/kg。
   放 RestrictedSubstance.limit 上，三次 MERGE 会互相覆盖，最后只剩一个，
   而且不会报错——这种错要等到 D11 判定才暴露。

3. 边的两端必须是已定义的节点标签。
   validate_model() 会检查，别绕过它。
"""

from __future__ import annotations

# ---------------------------------------------------------------- 节点

# 标签 -> 逻辑键。业务代码引用节点时用它，例如 entity_map 里写 clause_id。
NODE_KEYS: dict[str, str] = {
    "Category": "name",
    "Material": "name",
    # 不用 cas_no 当键：PAHs、芳香胺没有 CAS 号，
    # null 会让唯一约束形同虚设（多个 null 互相不冲突）。
    "RestrictedSubstance": "name",
    "Clause": "clause_id",
    "Certification": "name",
    "Market": "code",
}

# 标签 -> 唯一约束用哪些属性。默认就是逻辑键，Clause 是唯一例外。
#
# 为什么 Clause 要复合键：同一部法规有 v2020 和 v2026 两个版本，
# 两版的条款 clause_id 完全相同（id 里不含版本号）。
# 只约束 clause_id 的话，MERGE 会把两版合成一个节点，version 被后写的覆盖，
# 结果就是"版本对比"永远只能看到最新版，而且不报错。
# 加上 version 之后：6726 个 id 展开成 8950 个节点，两版能共存。
NODE_UNIQUE: dict[str, tuple[str, ...]] = {
    label: (key,) for label, key in NODE_KEYS.items()
}
NODE_UNIQUE["Clause"] = ("clause_id", "version")

# 标签 -> 允许的属性白名单。唯一键必须出现在这里，否则 SET 时会漏掉。
NODE_PROPS: dict[str, tuple[str, ...]] = {
    "Category": ("name", "code"),
    "Material": ("name", "aliases"),
    "RestrictedSubstance": ("name", "cas_no", "aliases"),
    "Clause": ("clause_id", "doc_id", "path", "text", "version", "effective_from"),
    "Certification": ("name", "issuer", "mandatory"),
    "Market": ("code",),
}

# ---------------------------------------------------------------- 边

# (起点标签, 关系类型, 终点标签)
#
# VALID_IN 出现两次是刻意的：Neo4j 的关系类型不要求端点唯一，
# "条款在哪些市场有效"和"认证在哪些市场有效"是两件事，用同一个类型名是合理的。
EDGES: tuple[tuple[str, str, str], ...] = (
    ("Category", "HAS_MATERIAL", "Material"),
    ("Material", "CONTAINS", "RestrictedSubstance"),
    ("RestrictedSubstance", "RESTRICTED_BY", "Clause"),
    # REQUIRES_CERT 有两种起点，语义不同，都要：
    #   Clause -> Certification   法源层：这条条款规定了该认证（四跳查询走这条）
    #   Material -> Certification 事实层：这个材质实际需要该认证（D10 判定用这条）
    # 文档只写了前者，但 entity_map 的 requires_cert 挂在材料上，
    # 只建前者的话认证节点会全孤立。
    ("Clause", "REQUIRES_CERT", "Certification"),
    ("Material", "REQUIRES_CERT", "Certification"),
    ("Clause", "VALID_IN", "Market"),
    ("Certification", "VALID_IN", "Market"),
    ("Clause", "APPLIES_TO", "Category"),
    ("Clause", "SUPERSEDES", "Clause"),
    ("Clause", "CITES", "Clause"),
)

# 关系类型 -> 边上允许的属性。
EDGE_PROPS: dict[str, tuple[str, ...]] = {
    # limit 必须在这里，不能在节点上（见文件头第 2 条纪律）
    "RESTRICTED_BY": ("limit", "basis"),
    # 不能叫 mandatory：Certification.mandatory 说的是"这个认证本身是否强制"，
    # 而边上要说的是"这条条款对这项认证的要求强度"，两回事。
    "REQUIRES_CERT": ("requirement",),
    # 不能叫 effective_from：节点上是条款自身生效日，
    # 边上是该条款在某个市场落地的日期，两者常常不同。
    "VALID_IN": ("in_force_from",),
    "SUPERSEDES": ("from_version", "to_version"),
}

# ---------------------------------------------------------------- 约束与索引


def constraint_name(label: str) -> str:
    """约束名 = 标签小写 + 键名，例如 clause_clause_id_version。"""
    return label.lower() + "_" + "_".join(NODE_UNIQUE[label])


def constraint_statements() -> list[str]:
    """每个标签一条唯一约束。必须在导数据之前执行。"""
    out = []
    for label, keys in NODE_UNIQUE.items():
        if len(keys) == 1:
            pattern = f"n.{keys[0]}"
        else:
            pattern = "(" + ", ".join(f"n.{k}" for k in keys) + ")"
        out.append(
            f"CREATE CONSTRAINT {constraint_name(label)} IF NOT EXISTS "
            f"FOR (n:{label}) REQUIRE {pattern} IS UNIQUE"
        )
    return out


def drop_legacy_statements() -> list[str]:
    """删掉早期只有单键的 Clause 约束。

    留着它会直接挡住导入：两版条款的 clause_id 相同，单键唯一约束不让进。
    报错信息是 ConstraintValidationFailed，看起来像数据脏了，其实是约束过期。
    """
    return [
        "DROP CONSTRAINT clause_id IF EXISTS",
        "DROP CONSTRAINT clause_clause_id IF EXISTS",
        "DROP CONSTRAINT clause_clause_id_version IF EXISTS",
    ]


def index_statements() -> list[str]:
    """查询热路径上的索引。

    clause_doc 给"某部法规的所有条款"用；
    clause_doc_path 给 D18 的引用反查用（按 path 找同一条款的不同版本）；
    material_alias 是 FULLTEXT，给 D5/D10 的别名匹配用
    （普通索引对 list 属性无效，必须 FULLTEXT）。
    """
    return [
        "CREATE INDEX clause_doc IF NOT EXISTS FOR (n:Clause) ON (n.doc_id)",
        "CREATE INDEX clause_doc_path IF NOT EXISTS FOR (n:Clause) ON (n.doc_id, n.path)",
        "CREATE INDEX substance_cas IF NOT EXISTS FOR (n:RestrictedSubstance) ON (n.cas_no)",
        "CREATE FULLTEXT INDEX material_alias IF NOT EXISTS "
        "FOR (n:Material) ON EACH [n.name, n.aliases]",
    ]


# ---------------------------------------------------------------- 自检


def validate_model() -> list[str]:
    """检查定义本身是否自洽。返回问题列表，空列表表示没问题。

    这是纯函数，不需要数据库，`python -m kb.graph_model` 就能跑。
    """
    problems: list[str] = []

    # 1 每条边的两端都必须是已定义的节点
    for src, rel, dst in EDGES:
        for label in (src, dst):
            if label not in NODE_KEYS:
                problems.append(f"边 {src}-[:{rel}]->{dst} 的端点 {label} 没有定义唯一键")

    # 2 每个标签都要有唯一键（MERGE 靠它做幂等）
    for label in NODE_KEYS:
        if label not in NODE_PROPS:
            problems.append(f"{label} 有唯一键但没在 NODE_PROPS 里声明属性")

    # 3 唯一约束用的每个属性都必须在属性白名单里，否则 SET 时会漏
    for label, keys in NODE_UNIQUE.items():
        props = NODE_PROPS.get(label, ())
        for key in keys:
            if key not in props:
                problems.append(f"{label} 的唯一约束用到 {key}，但它不在 NODE_PROPS 里，SET 时会漏")
        if NODE_KEYS.get(label) not in keys:
            problems.append(f"{label} 的逻辑键 {NODE_KEYS.get(label)} 不在唯一约束里")

    # 4 EDGE_PROPS 里的关系类型必须真的存在
    declared = {rel for _, rel, _ in EDGES}
    for rel in EDGE_PROPS:
        if rel not in declared:
            problems.append(f"EDGE_PROPS 声明了 {rel}，但 EDGES 里没有这条边")

    # 5 边的属性不能和节点的属性重名（否则看不出该读哪边）
    node_attr = {p for props in NODE_PROPS.values() for p in props}
    for rel, props in EDGE_PROPS.items():
        for p in props:
            if p in node_attr:
                problems.append(f"属性 {p} 同时出现在节点和边 {rel} 上，命名要区分")

    return problems


def summary() -> str:
    labels = "、".join(NODE_KEYS)
    rels = "、".join(sorted({rel for _, rel, _ in EDGES}))
    return (
        f"{len(NODE_KEYS)} 类节点：{labels}\n"
        f"{len(EDGES)} 条边（{len({r for _, r, _ in EDGES})} 种类型）：{rels}"
    )


if __name__ == "__main__":
    print(summary())
    print()
    issues = validate_model()
    if issues:
        print(f"自检失败，{len(issues)} 个问题：")
        for i in issues:
            print("  -", i)
        raise SystemExit(1)
    print("自检通过：边端点、唯一键、属性归属都自洽")
    print()
    print("约束语句：")
    for s in constraint_statements():
        print("  " + s)
