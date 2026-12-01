"""下载一页法规，存 raw.html 并生成 meta.json 骨架。"""
import hashlib
import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent


def fetch(url: str, rel_dir: str, meta: dict[str, object]) -> None:
    out = ROOT / "data" / "regs" / rel_dir
    out.mkdir(parents=True, exist_ok=True)
    r = httpx.get(
        url,
  
        timeout=60,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0 (research; contact: you@example.com)"},
    )
    _ = r.raise_for_status()
    _ = (out / "raw.html").write_bytes(r.content)
    meta.update(
        {"source_url": url, "sha256": hashlib.sha256(r.content).hexdigest()}
    )
    _ = (out / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"OK {rel_dir} {len(r.content)}B")


if __name__ == "__main__":
    url, rel_dir = sys.argv[1], sys.argv[2]
    fetch(
        url,
        rel_dir,
        {
            "id": rel_dir.split("/")[-1].rsplit("_v", 1)[0],
            "title": "TODO 填标题",
            "market": rel_dir.split("/")[0].upper(),
            "category": rel_dir.split("/")[1],
            "version": "v2025-01",
            "effective_from": "2025-01-01",
            "effective_to": "",
        },
    )
