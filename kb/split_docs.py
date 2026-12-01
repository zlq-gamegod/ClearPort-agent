"""遍历 data/regs 下法规，按条款切分并写出 clauses.jsonl。"""
import json
from pathlib import Path
from typing import cast

from kb.splitter import split_document

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "split" / "clauses.jsonl"


def read_text(d: Path) -> str:
    for name in ("raw.txt", "raw.html"):
        p = d / name
        if p.exists():
            return p.read_text(encoding="utf-8", errors="ignore")
    p = d / "raw.pdf"
    if p.exists():
        import pymupdf  

        with pymupdf.open(p) as doc:
            pages = [cast(str, page.get_text()) for page in doc]  # pyright: ignore[reportUnknownMemberType]
        return "\n".join(pages)
    raise FileNotFoundError(f"{d} 没有可读正文")


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with OUT.open("w", encoding="utf-8") as f:
        for meta_path in sorted((ROOT / "data" / "regs").rglob("meta.json")):
            meta = cast(
                dict[str, object],
                json.loads(meta_path.read_text(encoding="utf-8")),
            )
            text = read_text(meta_path.parent)
            clauses = split_document(
                text,
                str(meta.get("id") or ""),
                str(meta.get("version") or ""),
                str(meta.get("effective_from") or ""),
            )
            for c in clauses:
                _ = f.write(json.dumps(c.__dict__, ensure_ascii=False) + "\n")
            total += len(clauses)
            print(f"{str(meta.get('id') or ''):>40} {len(clauses):>5} 条")
    print(f"\n合计 {total} 条 -> {OUT}")


if __name__ == "__main__":
    main()
