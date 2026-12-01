"""D2 验收脚本：检查 data/regs/ 下每份法规的 meta 与正文是否合格。

它只做判断，不抓数据、不改数据。检查六件事：
  1. 8 个必需字段齐全且非空
  2. market 只能是 EU / US / JP
  3. 目录里有 raw.txt / raw.html / raw.pdf 之一
  4. 正文体积够大（排除抓取失败只存了个错误页）
  5. 正文的 sha256 与 meta 里记的一致（证明文件没被改过）
  6. 整批数据里「同 id 多版本」至少有 2 组（D18 版本窗口的实验素材）

用法：
    python scripts/check_meta.py                # 检查 data/regs
    python scripts/check_meta.py --dir 某路径    # 检查别的目录（造测试数据时用）

退出码：0 = 全部通过，1 = 有问题，2 = 目录不存在
"""

import argparse
import hashlib
import json
import re
import sys
from collections import defaultdict
from io import TextIOWrapper
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REGS = ROOT / "data" / "regs"

# 必需字段。注意 effective_to 不在里面：现行有效的法规这个值本来就是空的，
# 设成必填会逼你给每份现行法规编一个假日期，比缺字段更危险。
REQUIRED = [
    "id",
    "title",
    "market",
    "category",
    "version",
    "effective_from",
    "source_url",
    "sha256",
]
VALID_MARKETS = {"EU", "US", "JP"}
BODY_CANDIDATES = ("raw.txt", "raw.html", "raw.pdf")

MIN_BODY_BYTES = 2000              # 小于这个体积基本是抓了错误页
MIN_MULTI_VERSION_GROUPS = 2       # D18 至少需要两组新旧同 id

RE_SHA256 = re.compile(r"^[0-9a-f]{64}$")
RE_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def as_str(value: object) -> str:
    """将 meta 字段安全转换为字符串：仅接受 str，其余视为空串。"""
    return value if isinstance(value, str) else ""


def check_one(
    meta_path: Path, errors: list[str], warnings: list[str]
) -> dict[str, object] | None:
    """检查单份法规，返回 meta（解析失败返回 None）。"""
    d = meta_path.parent
    try:
        meta = cast(object, json.loads(meta_path.read_text(encoding="utf-8")))
    except Exception as e:
        errors.append(f"{d.name}: meta.json 解析失败 —— {e}")
        return None

    if not isinstance(meta, dict):
        errors.append(f"{d.name}: meta.json 顶层不是对象")
        return None
    meta_dict = cast(dict[str, object], meta)

    # 1) 必需字段
    for key in REQUIRED:
        value = meta_dict.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            errors.append(f"{d.name}: 缺字段 {key}")

    # 2) market 合法
    market = as_str(meta_dict.get("market"))
    if market and market not in VALID_MARKETS:
        errors.append(
            f"{d.name}: market 非法（{market}），只能是 {'/'.join(sorted(VALID_MARKETS))}"
        )

    # 3) 正文文件
    body = next((d / n for n in BODY_CANDIDATES if (d / n).exists()), None)
    if body is None:
        errors.append(f"{d.name}: 目录下没有 {' / '.join(BODY_CANDIDATES)}")
        return meta_dict

    # 4) 正文体积
    size = body.stat().st_size
    if size < MIN_BODY_BYTES:
        errors.append(f"{d.name}: 正文过小（{size}B < {MIN_BODY_BYTES}B），可能抓取失败")

    # 5) sha256
    recorded = as_str(meta_dict.get("sha256")).strip().lower()
    if recorded:
        if not RE_SHA256.match(recorded):
            errors.append(f"{d.name}: sha256 格式不对（应为 64 位十六进制）")
        elif sha256_of(body) != recorded:
            errors.append(f"{d.name}: sha256 不匹配（文件被改过，或抓取不完整）")

    # 提醒级：不影响 D2 出口，但 D18 会用到
    eff_from = as_str(meta_dict.get("effective_from")).strip()
    if eff_from and not RE_DATE.match(eff_from):
        warnings.append(f"{d.name}: effective_from 不是 YYYY-MM-DD（{eff_from}）")
    version = as_str(meta_dict.get("version")).strip()
    if version and not version.startswith("v"):
        warnings.append(f"{d.name}: version 建议带 v 前缀（当前 {version}）")

    return meta_dict


def main() -> int:
    ap = argparse.ArgumentParser()
    _ = ap.add_argument("--dir", default=str(DEFAULT_REGS), help="法规根目录")
    args = ap.parse_args()

    regs = Path(cast(str, args.dir))
    if not regs.is_dir():
        print(f"目录不存在: {regs}")
        print("先建骨架：mkdir -p data/regs/{eu,us,jp}/{electronics,toys,cosmetics}")
        return 2

    errors: list[str] = []
    warnings: list[str] = []
    by_id: dict[str, list[str]] = defaultdict(list)
    count = 0

    for meta_path in sorted(regs.rglob("meta.json")):
        count += 1
        meta = check_one(meta_path, errors, warnings)
        if not meta:
            continue
        by_id[as_str(meta.get("id")) or "?"].append(
            as_str(meta.get("version")) or "?"
        )

    multi = {k: v for k, v in by_id.items() if len(v) > 1}

    print(f"法规份数: {count}")
    print(f"唯一 id:  {len(by_id)}")
    print(f"同 id 多版本: {len(multi)} 组")
    for doc_id, versions in sorted(multi.items()):
        print(f"  - {doc_id}: {versions}")

    if warnings:
        print(f"\n提醒 {len(warnings)} 条（不影响 D2 出口，D18 前处理）:")
        for w in warnings:
            print(f"  ~ {w}")

    if errors:
        print(f"\n错误 {len(errors)} 条:")
        for e in errors:
            print(f"  ! {e}")

    if count == 0:
        print("\n结论: FAIL —— 一份 meta.json 都没找到，先把数据放进来")
        return 1
    if len(multi) < MIN_MULTI_VERSION_GROUPS:
        print(
            f"\n结论: FAIL —— 同 id 多版本只有 {len(multi)} 组，"
            + f"至少要 {MIN_MULTI_VERSION_GROUPS} 组（D18 要用）"
        )
        return 1
    if errors:
        print(f"\n结论: FAIL —— {len(errors)} 条错误待修")
        return 1

    print("\n结论: PASS")
    return 0


if __name__ == "__main__":
    try:
        cast(TextIOWrapper, sys.stdout).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main())
