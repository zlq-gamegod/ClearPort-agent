"""校验三层数据的品类与市场是否对得上（D2 出口检查，D4/D5/D13 的前置条件）。

检查五件事：
  1. taxonomy.yaml 自身：code 与中文名不重复，一个商品市场只属于一个辖区
  2. products.json：category 必须在对照表里，category_code 必须与映射一致
  3. 法规 meta.json：category / market 必须是对照表里的 code
  4. 覆盖度：每个有商品的品类、每个商品市场所属辖区，至少要有 1 份法规
  5. 打印「品类 × 辖区」覆盖矩阵，标出空格子

用法：
    python scripts/check_taxonomy.py
退出码：0 通过 / 1 有错误
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
TAXONOMY = ROOT / "data" / "taxonomy.yaml"
PRODUCTS = ROOT / "data" / "products.json"
ENTITY_MAP = ROOT / "data" / "entity_map.yaml"
REGS = ROOT / "data" / "regs"

errors: list[str] = []
warnings: list[str] = []


def load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def main() -> int:
    if not TAXONOMY.exists():
        print(f"找不到 {TAXONOMY}")
        return 1

    tax = load_yaml(TAXONOMY)
    cat2name: dict[str, str] = dict(tax.get("categories") or {})
    markets: dict[str, list[str]] = dict(tax.get("markets") or {})

    # ---- 1. 对照表自身 ----
    if len(set(cat2name.values())) != len(cat2name):
        errors.append("taxonomy.categories 里有重复的中文名")
    name2cat = {v: k for k, v in cat2name.items()}

    country2region: dict[str, str] = {}
    for region, countries in markets.items():
        for c in countries:
            if c in country2region:
                errors.append(
                    f"市场 {c} 同时属于 {country2region[c]} 和 {region}，D13 会重复检索"
                )
            country2region[c] = region

    # ---- 2. 商品 ----
    products = json.loads(PRODUCTS.read_text(encoding="utf-8"))
    product_cats: set[str] = set()
    product_regions: set[str] = set()
    for p in products:
        sku = p.get("sku", "?")
        cat, code = p.get("category"), p.get("category_code")
        if cat not in name2cat:
            errors.append(f"{sku}: 品类「{cat}」不在 taxonomy 里")
        elif code != name2cat[cat]:
            errors.append(f"{sku}: category_code={code} 与品类「{cat}」应有的 {name2cat[cat]} 不一致")
        else:
            product_cats.add(code)

        for m in p.get("markets", []):
            if m not in country2region:
                errors.append(f"{sku}: 市场 {m} 不在 taxonomy.markets 里")
            else:
                product_regions.add(country2region[m])

    # ---- 3. 法规 meta ----
    coverage: dict[tuple[str, str], int] = defaultdict(int)
    reg_cats: set[str] = set()
    for meta_path in sorted(REGS.rglob("meta.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        cat, market = meta.get("category"), meta.get("market")
        if cat not in cat2name:
            errors.append(f"{meta_path.parent.name}: category={cat} 不是 taxonomy 里的 code")
        if market not in markets:
            errors.append(f"{meta_path.parent.name}: market={market} 不是 taxonomy 里的辖区")
        if cat in cat2name and market in markets:
            coverage[(cat, market)] += 1
            reg_cats.add(cat)

    # ---- 4. 覆盖度 ----
    for cat in sorted(product_cats - reg_cats):
        errors.append(f"品类 {cat}：有商品但没有一份法规（D5 检索会命中 0 条）")
    for region in sorted(product_regions):
        if not any(m == region for (_, m) in coverage):
            errors.append(f"辖区 {region}：有商品但没有法规")

    # entity_map 的品类也要能对上
    if ENTITY_MAP.exists():
        em = load_yaml(ENTITY_MAP)
        for c in em.get("categories") or []:
            if c.get("code") not in cat2name:
                errors.append(f"entity_map 品类「{c.get('name')}」的 code={c.get('code')} 不在 taxonomy 里")
            elif cat2name[c["code"]] != c.get("name"):
                warnings.append(
                    f"entity_map 品类名「{c.get('name')}」与 taxonomy 的「{cat2name[c['code']]}」不一致"
                )

    # ---- 打印 ----
    regions = sorted(markets)
    print(f"品类 {len(cat2name)} 个，辖区 {len(regions)} 个，商品 {len(products)} 条")
    print(f"法规 {sum(coverage.values())} 份\n")

    head = "品类".ljust(16) + "".join(r.ljust(8) for r in regions)
    print(head)
    print("-" * (16 + 8 * len(regions)))
    for code in cat2name:
        row = f"{cat2name[code]}".ljust(16)
        for r in regions:
            n = coverage.get((code, r), 0)
            row += (str(n) if n else "—").ljust(8)
        print(row)

    if warnings:
        print(f"\n提醒 {len(warnings)} 条:")
        for w in warnings:
            print("  ~", w)
    if errors:
        print(f"\n错误 {len(errors)} 条:")
        for e in errors:
            print("  !", e)
        print("\n结论: FAIL")
        return 1

    print("\n结论: PASS")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
