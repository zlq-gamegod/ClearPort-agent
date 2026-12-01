import json
from datetime import datetime
from pathlib import Path

from mcp.server.fastmcp import FastMCP

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "filings"
mcp = FastMCP("filing-server")


def ok(**d: object) -> str:
    return json.dumps({"ok": True, **d}, ensure_ascii=False)


def fail(m: str, h: str) -> str:
    return json.dumps({"ok": False, "error": m, "hint": h}, ensure_ascii=False)


@mcp.tool()
def generate_filing_form(case_id: str, market: str, findings: list[dict[str, object]]) -> str:
    """生成合规申报单（JSON），写入 data/filings/。

    会创建文件、可能被提交给监管方，**必须先取得人工审批**。
    当结论为"可售"或"有条件可售"、且用户明确要求出具申报材料时调用。
    """
    _ = OUT.mkdir(parents=True, exist_ok=True)
    doc: dict[str, object] = {
        "case_id": case_id, "market": market,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "findings": findings,
        "status": "draft",
    }
    path = OUT / f"{case_id}_{market}_{datetime.now():%Y%m%d%H%M%S}.json"
    _ = path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return ok(path=str(path), bytes=path.stat().st_size)


@mcp.tool()
def export_pdf(filing_path: str) -> str:
    """把申报单 JSON 导出为 PDF。写级别。

    当用户要求"给我一份能打印的申报单"时调用，需审批。
    """
    p = Path(filing_path).resolve()
    # 不能用 startswith：data/filings_backup/x.json 也满足 "data/filings" 前缀
    if not p.is_relative_to(OUT.resolve()):
        return fail("路径越界", "只允许导出 data/filings/ 下的文件，不要传别的路径")
    if not p.exists():
        return fail(f"文件不存在: {filing_path}", "先调用 generate_filing_form 生成")
    out = p.with_suffix(".pdf")
    _ = out.write_bytes(b"%PDF-1.4\n% placeholder\n")     # 真实实现用 reportlab
    return ok(path=str(out))


if __name__ == "__main__":
    mcp.run(transport="stdio")