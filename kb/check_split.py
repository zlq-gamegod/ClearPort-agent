"""随机抽 N 条，把 text 反查回原文，打印上下文供人工核对。"""
import argparse
import json
import random
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parent.parent


def as_str(value: object) -> str:
    """将 JSON 字段安全转换为字符串：仅接受 str，其余视为空串。"""
    return value if isinstance(value, str) else ""


def read_raw(doc_id: str) -> str:
    """按 doc_id 找回原文。

    US/JP 的目录是 {id}_{version}，EU 的目录只有 {id}，
    所以先按带版本号的找，找不到再按裸 id 兜底。
    """
    regs = ROOT / "data" / "regs"
    dirs = list(regs.rglob(f"{doc_id}_v*")) or list(regs.rglob(doc_id))
    for d in dirs:
        for name in ("raw.txt", "raw.html"):
            p = d / name
            if p.exists():
                return p.read_text(encoding="utf-8", errors="ignore")
    return ""


def main() -> None:
    ap = argparse.ArgumentParser()
    _ = ap.add_argument("--sample", type=int, default=20)
    args = ap.parse_args()

    with (ROOT / "data" / "split" / "clauses.jsonl").open(encoding="utf-8") as f:
        rows = [cast(dict[str, object], json.loads(line)) for line in f]
    sample_size = min(cast(int, args.sample), len(rows))
    for row in random.sample(rows, sample_size):
        doc_id = as_str(row.get("doc_id"))
        text = as_str(row.get("text"))
        raw = read_raw(doc_id)
        idx = raw.find(text[:40])
        print("=" * 78)
        print(f"id   : {as_str(row.get('clause_id'))}")
        print(f"path : {as_str(row.get('path'))}")
        if idx >= 0:
            print(f"上下文: ...{raw[max(0, idx - 80): idx + len(text) + 80]}...")
        else:
            print("!! 反查失败：这段文字在原文里找不到，可能被改写过")
        print(f"正文 : {text[:300]}")


if __name__ == "__main__":
    main()
