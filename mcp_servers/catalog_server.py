import difflib
import json
import sys
from pathlib import Path
from typing import cast

import yaml
from mcp.server.fastmcp import FastMCP

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

mcp = FastMCP("catalog-server")

PRODUCTS = ROOT / "data" / "products.json"
TAXONOMY = ROOT / "data" / "taxonomy.yaml"

Row = dict[str, object]

_rows: list[Row] = []
_rows_mtime: float = -1.0
_tax: dict[str, object] | None = None

MAX_LIMIT = 100


def ok(**d: object) -> str:
    return json.dumps({"ok": True, **d}, ensure_ascii=False)


def fail(msg: str, hint: str) -> str:
    return json.dumps({"ok": False, "error": msg, "hint": hint}, ensure_ascii=False)


def s(row: Row, key: str) -> str:
    v = row.get(key)
    return v if isinstance(v, str) else ""


def lst(row: Row, key: str) -> list[str]:
    v = row.get(key)
    if not isinstance(v, list):
        return []
    return [str(x) for x in cast(list[object], v)]


def dct(row: Row, key: str) -> dict[str, object]:
    v = row.get(key)
    return cast(dict[str, object], v) if isinstance(v, dict) else {}


def products() -> list[Row]:
    """读商品表；文件改动后自动重载。"""
    global _rows, _rows_mtime
    try:
        mtime = PRODUCTS.stat().st_mtime
    except OSError as e:
        raise RuntimeError(f"读不到商品表 {PRODUCTS.name}: {e}") from e
    if mtime != _rows_mtime:
        raw = cast(object, json.loads(PRODUCTS.read_text(encoding="utf-8")))
        if not isinstance(raw, list):
            raise RuntimeError("products.json 顶层必须是数组")
        _rows = [cast(Row, x) for x in cast(list[object], raw) if isinstance(x, dict)]
        _rows_mtime = mtime
    return _rows


def taxonomy() -> dict[str, object]:
    global _tax
    if _tax is None:
        raw = cast(object, yaml.safe_load(TAXONOMY.read_text(encoding="utf-8")))
        _tax = cast(dict[str, object], raw) if isinstance(raw, dict) else {}
    return _tax


def cat_map() -> dict[str, str]:
    """英文 code -> 中文展示名。"""
    cats = taxonomy().get("categories")
    if not isinstance(cats, dict):
        return {}
    return {str(k): str(v) for k, v in cast(dict[str, object], cats).items()}


def market_map() -> dict[str, list[str]]:
    """辖区 -> 国家码列表。"""
    mk = taxonomy().get("markets")
    if not isinstance(mk, dict):
        return {}
    out: dict[str, list[str]] = {}
    for jur, codes in cast(dict[str, object], mk).items():
        out[str(jur)] = [str(c).upper() for c in cast(list[object], codes)] if isinstance(codes, list) else []
    return out


def to_code(value: str) -> str:
    """中文品类名或英文 code 都接受，返回英文 code；识别不了返回空串。

    模型对一个参数可能传哪种写法没有稳定习惯，两种都收比在 docstring 里祈祷它照做更可靠。
    """
    v = value.strip()
    if not v:
        return ""
    for code, name in cat_map().items():
        if v.lower() == code.lower() or v == name:
            return code
    return ""


def to_jurisdiction(market: str) -> str:
    """DE -> EU；EU -> EU（原样）；未知 -> 空串。"""
    m = market.strip().upper()
    if not m:
        return ""
    for jur, codes in market_map().items():
        if m == jur.upper() or m in codes:
            return jur
    return ""


def row_category_code(p: Row) -> str:
    return s(p, "category_code") or to_code(s(p, "category"))


def find(sku: str) -> Row | None:
    key = sku.strip().upper()
    for p in products():
        if s(p, "sku").upper() == key:
            return p
    return None


def sku_hint(raw: str = "") -> str:
    """SKU 不存在时给候选，而不是让模型再猜一次。"""
    if not raw.strip():
        return "sku 不能为空。先调用 list_products（可按品类过滤）拿到 SKU，再取档案。"
    all_sku = [s(p, "sku") for p in products()]
    head = "、".join(all_sku[:5])
    return f"共有 {len(all_sku)} 个 SKU，例：{head}。不确定时调用 list_products 让用户选，不要凭名字猜 SKU。"


def sku_fail(raw: str) -> str:
    """SKU 缺失/不存在统一出口：空串和数据里没有，是两种不同的错。"""
    return fail(f"SKU 不存在: {raw}" if raw.strip() else "sku 为空", sku_hint(raw))


def full(p: Row) -> dict[str, object]:
    markets = lst(p, "markets")
    return {
        "sku": s(p, "sku"),
        "name": s(p, "name"),
        "category": s(p, "category"),
        "category_code": row_category_code(p),
        "materials": lst(p, "materials"),
        "materials_declared": lst(p, "materials_declared"),
        "origin": s(p, "origin"),
        "markets": markets,
        "jurisdictions": sorted({j for j in (to_jurisdiction(m) for m in markets) if j}),
        "attachments": dct(p, "attachments"),
        "certs_held": lst(p, "certs_held"),
        "hs_code": s(p, "hs_code"),
        "supplier": dct(p, "supplier"),
        "version": p.get("version"),
        "updated_at": s(p, "updated_at"),
    }


MATERIAL_NOTE = (
    "materials 是图谱规范名，可直接作为 query_applicable_clauses 的 material 参数；"
    "materials_declared 是供应商申报原文，只用于核对，不要拿去查图（查不到不等于没限制）。"
)


@mcp.tool()
def get_product(sku: str) -> str:
    """按 SKU 取商品完整档案：名称、品类、材质、原产国、目标市场、已附材料、已持认证、供应商。

    已知 SKU、需要确认商品实际材质/目标市场/持有证书时调用。
    只想知道材质清单用 list_bom；不知道 SKU 用 list_products。
    """
    try:
        p = find(sku)
    except Exception as e:
        return fail(f"商品表读取失败: {e}", "检查 data/products.json 是否存在且是合法 JSON 数组")
    if p is None:
        return sku_fail(sku)
    return ok(product=full(p), note=MATERIAL_NOTE)


@mcp.tool()
def list_products(category: str = "", market: str = "", limit: int = 20) -> str:
    """列出商品，可按品类或市场过滤。SKU 查不到、需要给用户候选时调用。

    category 可传中文名（玩具）或英文 code（toys）；market 可传国家码（DE）或辖区（EU），
    传辖区时会把该辖区下所有国家的商品都列出来。
    """
    cat = category.strip()
    mkt = market.strip()
    try:
        rows = products()
    except Exception as e:
        return fail(f"商品表读取失败: {e}", "检查 data/products.json")

    code = ""
    if cat:
        code = to_code(cat)
        if not code:
            avail = "、".join(f"{n}({c})" for c, n in cat_map().items())
            return fail(f"未知品类: {category}", f"可用品类：{avail}。不确定就传空字符串列出全部。")

    jur = ""
    if mkt:
        jur = to_jurisdiction(mkt)
        if not jur:
            pairs = "、".join(f"{j}({'/'.join(c)})" for j, c in market_map().items())
            return fail(f"未知市场: {market}", f"可用市场：{pairs}。传空字符串表示不按市场过滤。")

    hits: list[Row] = []
    for p in rows:
        if code and row_category_code(p) != code:
            continue
        if mkt:
            pms = [x.upper() for x in lst(p, "markets")]
            if mkt.upper() in pms:
                pass
            elif not any(to_jurisdiction(x) == jur for x in pms):
                continue
        hits.append(p)

    n = max(1, min(int(limit), MAX_LIMIT))
    shown = hits[:n]
    return ok(
        count=len(hits),
        returned=len(shown),
        filters={"category": code or "", "market": mkt.upper(), "jurisdiction": jur},
        products=[
            {
                "sku": s(p, "sku"),
                "name": s(p, "name"),
                "category": s(p, "category"),
                "markets": lst(p, "markets"),
            }
            for p in shown
        ],
        note="" if len(hits) <= n else f"共 {len(hits)} 条，只返回前 {n} 条；调大 limit 或加过滤条件。",
    )


@mcp.tool()
def list_bom(sku: str) -> str:
    """取商品的材质清单（BOM）。查图谱前确认材质名时调用。

    materials 里的名称可直接作为 query_applicable_clauses 的 material 参数；
    materials_declared 是供应商原文，不能直接查图。要完整档案用 get_product。
    """
    try:
        p = find(sku)
    except Exception as e:
        return fail(f"商品表读取失败: {e}", "检查 data/products.json")
    if p is None:
        return sku_fail(sku)
    mats = lst(p, "materials")
    return ok(
        sku=s(p, "sku"),
        materials=mats,
        materials_declared=lst(p, "materials_declared"),
        use_for_graph=mats,
        note=MATERIAL_NOTE,
    )


@mcp.tool()
def get_attachment_status(sku: str) -> str:
    """查某 SKU 的附件齐备情况：哪些已收、哪些缺失。

    判断"缺证影响什么"要结合法规要求，用 find_missing_attachments 或图谱侧工具；
    本工具只回答"手上有什么"。
    """
    try:
        p = find(sku)
    except Exception as e:
        return fail(f"商品表读取失败: {e}", "检查 data/products.json")
    if p is None:
        return sku_fail(sku)

    att = dct(p, "attachments")
    detail = {
        k: {"present": v is True, "updated_at": None, "expires_at": None}
        for k, v in att.items()
    }
    present = sorted(k for k, v in att.items() if v is True)
    missing = sorted(k for k, v in att.items() if v is not True)
    return ok(
        sku=s(p, "sku"),
        present=present,
        missing=missing,
        attachments=detail,
        schema_note="products.json 目前只记录 present；updated_at / expires_at 为 null 表示未采集，"
        + "不能据此判断附件是否过期，需要时请人工核对扫描件。",
    )


@mcp.tool()
def get_certs_held(sku: str) -> str:
    """查商品实际已持有的认证清单。

    "该办哪些证"由法规侧决定（query_applicable_clauses），本工具只说"已经有什么"，
    两者做差得到缺口。
    """
    try:
        p = find(sku)
    except Exception as e:
        return fail(f"商品表读取失败: {e}", "检查 data/products.json")
    if p is None:
        return sku_fail(sku)

    names = lst(p, "certs_held")
    return ok(
        sku=s(p, "sku"),
        certs=[{"name": n, "valid_until": None, "issuer": None} for n in names],
        certs_held=names,
        schema_note="当前数据只有证书名称，没有有效期与签发方；不能据此判断证书是否过期。",
    )


@mcp.tool()
def search_products_by_material(material: str) -> str:
    """按材质反查商品：某材质出问题，哪些 SKU 受影响。

    material 传图谱规范名（如 锂离子电池）。会同时返回申报文本命中的商品，
    但那组不能直接当作"含该材质"的证据。
    """
    name = material.strip()
    if not name:
        return fail("material 为空", "传一个材质规范名，如 锂离子电池 / ABS / 棉。")
    try:
        rows = products()
    except Exception as e:
        return fail(f"商品表读取失败: {e}", "检查 data/products.json")

    exact: list[Row] = []
    declared: list[tuple[Row, str]] = []
    for p in rows:
        if name in lst(p, "materials"):
            exact.append(p)
            continue
        # 只在申报文本里找"包含该词"的项，并把原文片段带回去。
        # 不做反向包含（d in name）：query 比申报项长时几乎必中，纯噪声。
        low = name.lower()
        hit = next((d for d in lst(p, "materials_declared") if low in d.lower()), "")
        if hit:
            declared.append((p, hit))

    if not exact and not declared:
        pool = sorted({m for p in rows for m in lst(p, "materials")})
        near = difflib.get_close_matches(name, pool, n=3, cutoff=0.4)
        hint = f"图中材质名示例：{'、'.join(pool[:8])}。"
        if near:
            hint = f"是不是想问：{'、'.join(near)}？" + hint
        return fail(f"没有商品用到材质 {name}", hint)

    return ok(
        material=name,
        count=len(exact),
        products=[{"sku": s(p, "sku"), "name": s(p, "name")} for p in exact],
        declared_matches=[
            {"sku": s(p, "sku"), "name": s(p, "name"), "matched_text": text}
            for p, text in declared
        ],
        # declared 命中不能当作"含该材质"的证据：文本里可能是否定语境。
        # 实测 material="铅" 会命中 "无铅焊锡"，结论正好相反。
        warning=""
        if exact
        else f"规范名无命中，以上只是申报文本里出现过「{name}」，可能是否定语境（如「无{name}焊锡」）"
        + "或不同物质，不能据此认定受影响，需人工核对 BOM。",
        note="declared_matches 的材质名与图谱不一致，不能直接用于查图。"
        if declared
        else "",
    )


@mcp.tool()
def compare_products(sku_a: str, sku_b: str) -> str:
    """对比两个商品的材质、市场、附件差异。只比对，不下合规结论。

    判断能否复用此前结论时用；复用前必须重跑合规检查，因为法规侧可能也变了。
    """
    try:
        a, b = find(sku_a), find(sku_b)
    except Exception as e:
        return fail(f"商品表读取失败: {e}", "检查 data/products.json")
    for raw, p in ((sku_a, a), (sku_b, b)):
        if p is None:
            return sku_fail(raw)

    assert a is not None and b is not None  # 上面已保证

    ma, mb = set(lst(a, "materials")), set(lst(b, "materials"))
    ka, kb = set(lst(a, "markets")), set(lst(b, "markets"))
    aa, ab = dct(a, "attachments"), dct(b, "attachments")

    return ok(
        sku_a=s(a, "sku"),
        sku_b=s(b, "sku"),
        diff={
            "materials": {"only_a": sorted(ma - mb), "only_b": sorted(mb - ma), "shared": sorted(ma & mb)},
            "markets": {"only_a": sorted(ka - kb), "only_b": sorted(kb - ka), "shared": sorted(ka & kb)},
            "attachments": {
                "only_a": sorted(k for k, v in aa.items() if v is True and ab.get(k) is not True),
                "only_b": sorted(k for k, v in ab.items() if v is True and aa.get(k) is not True),
            },
        },
        category_diff={
            "a": row_category_code(a),
            "b": row_category_code(b),
            "same": row_category_code(a) == row_category_code(b),
        },
        note="只比对不判定。品类不同或材质不同时，此前结论不能直接复用。",
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
