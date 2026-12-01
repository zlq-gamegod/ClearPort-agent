"""算 R@1 / R@5，三种通道对比。"""
import argparse
import json
from pathlib import Path
from typing import cast

from kb.retriever import HybridRetriever

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modes", default="bm25,vector,hybrid")
    args = ap.parse_args()
    modes = cast(str, args.modes)

    with (ROOT / "eval" / "retrieval_cases.jsonl").open(encoding="utf-8") as f:
        cases = [cast(dict[str, object], json.loads(line)) for line in f]
    r = HybridRetriever()

    for mode in modes.split(","):
        mode = mode.strip()
        if not mode:
            continue
        hit1 = hit5 = 0
        for c in cases:
            query = str(c.get("query") or "")
            expected_raw = c.get("expected")
            expected = set(
                str(x) for x in expected_raw
            ) if isinstance(expected_raw, list) else set()
            got = r.search(query, top_k=5, mode=mode)
            hit5 += bool(expected & set(got))
            hit1 += bool(expected & set(got[:1]))
        n = len(cases)
        print(f"{mode:<8} R@1={hit1 / n:.3f}  R@5={hit5 / n:.3f}")


if __name__ == "__main__":
    main()
