# pyright: reportExplicitAny=false, reportAny=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownParameterType=false
import json
from pathlib import Path
from typing import Any, cast

import numpy  # 必须预导入：pymupdf 的表格识别依赖它

_ = numpy  # 显式引用，表明这是有意的预导入（消除未使用告警）
import pymupdf

from mcp.server.fastmcp import FastMCP

ROOT = Path(__file__).resolve().parent.parent

mcp = FastMCP("doc-server")

MAX_TEXT = 40000

# 只允许读这些类型；其余一律拒绝（避免模型传 .env / chroma.sqlite3 把密钥或索引读出去）
ALLOW_SUFFIX = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
DENY_PARTS = {".env", ".git", ".venv", "chroma", "qdrant", "__pycache__"}

_ocr_engine_cache: Any = None  # 引擎实例缓存；可变状态用小写，避免被当作常量


def ok(**d: object) -> str:
    return json.dumps({"ok": True, **d}, ensure_ascii=False)


def fail(msg: str, hint: str) -> str:
    return json.dumps({"ok": False, "error": msg, "hint": hint}, ensure_ascii=False)


def resolve(path: str) -> tuple[Path | None, str, str]:
    """把用户/模型给的路径收口成项目内合法文档。返回 (路径, 错误, 提示)。"""
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    try:
        p = p.resolve()
        _ = p.relative_to(ROOT)  # 仅用于越界校验，返回值不需要
    except ValueError:
        return None, f"路径越界: {path}", "只能读项目目录内的文档，例如 data/samples/spec.pdf"
    except OSError:
        return None, f"路径无法解析: {path}", "检查路径是否有非法字符"

    if p.name.startswith(".") or DENY_PARTS & set(p.parts):
        return None, f"{p.name} 是配置/密钥/索引，不是文档", "这里只读 PDF 与图片；配置不要通过工具读"
    if not p.exists():
        return None, f"文件不存在: {path}", "确认路径相对项目根目录，且文件已下载到 data/ 下"
    if p.suffix.lower() not in ALLOW_SUFFIX:
        return None, f"不支持的类型: {p.suffix or '(无后缀)'}", f"支持 {', '.join(sorted(ALLOW_SUFFIX))}"
    return p, "", ""


@mcp.tool()
def parse_pdf(path: str) -> str:
    try:
        p, err, hint = resolve(path)
        if p is None:
            return fail(err, hint)
        with pymupdf.open(p) as doc:
            pages = [str(page.get_text()) for page in doc]
        if not any(t.strip() for t in pages):
            return fail("PDF 无文字层（扫描件）", "调用 ocr_image 对该 PDF 逐页识别")
        text = "\n\n".join(pages)
        return ok(pages=len(pages), truncated=len(text) > MAX_TEXT, text=text[:MAX_TEXT])
    except Exception as e:
        # 只捕 TimeoutError 会把其他异常直接抛穿，把整个 server 进程打死
        return fail(f"解析失败: {type(e).__name__}: {e}", "换更小的文件，或只解析前 20 页")


@mcp.tool()
def extract_table(path: str, page: int = 1) -> str:
    """从 PDF 指定页抽取表格，返回二维数组。

    当需要读取规格参数表、材质清单表时调用。page 从 1 开始。
    """
    try:
        p, err, hint = resolve(path)
        if p is None:
            return fail(err, hint)
        with pymupdf.open(p) as doc:
            total = len(doc)
            if page < 1 or page > total:
                return fail(f"页码越界: {page}/{total}", f"传 1 到 {total} 之间的值")
            finder = doc[page - 1].find_tables()
            tables = list(getattr(finder, "tables", []) or [])
            data = [
                ["" if c is None else str(c) for c in row]
                for t in tables
                for row in t.extract()
            ]
        if not data:
            return fail(f"第 {page} 页没有识别到表格",
                        "改用 parse_pdf 读文本；若原文是图片表格，调用 ocr_image")
        return ok(page=page, tables=data)
    except Exception as e:
        return fail(f"抽表失败: {type(e).__name__}: {e}", "缩小到单页处理；仍失败则改用 parse_pdf + ocr_image")


def _ocr_engine() -> Any:
    """RapidOCR 引擎只建一次：每次新建会重新加载~20MB 模型。"""
    global _ocr_engine_cache
    if _ocr_engine_cache is None:
        from rapidocr_onnxruntime import RapidOCR  # pyright: ignore[reportMissingTypeStubs]

        _ocr_engine_cache = RapidOCR()
    return _ocr_engine_cache


@mcp.tool()
def ocr_image(path: str) -> str:
    """对图片或扫描页做 OCR，返回文字。

    当 PDF 无文字层、或用户上传的是拍照标签时调用。OCR 结果可能带错字，
    引用进报告前必须人工核对。
    """
    try:
        p, err, hint = resolve(path)
        if p is None:
            return fail(err, hint)

        # RapidOCR：纯 pip 安装，不依赖系统里的 tesseract 可执行文件
        # pytesseract：只有装了 tesseract 本体才可用，作为兜底
        text = ""
        try:
            res, _ = _ocr_engine()(str(p))
            if res:
                text = "\n".join(str(line[1]) for line in res)
        except Exception:
            text = ""
        if not text.strip():
            try:
                import pytesseract  # pyright: ignore[reportMissingTypeStubs]
                from PIL import Image

                text = pytesseract.image_to_string(Image.open(p), lang="chi_sim+eng")
            except Exception as e:
                return fail(f"OCR 引擎不可用: {type(e).__name__}: {e}",
                            "确认 rapidocr-onnxruntime 已安装；或先安装 tesseract 本体")

        text = cast(str, text).strip()  # tesseract 返回 bytes|str，这里统一按 str 处理
        if len(text) < 10:
            return fail("OCR 结果过短", "确认图片清晰度与方向；仍失败则请用户提供文字版")
        return ok(truncated=len(text) > MAX_TEXT, text=text[:MAX_TEXT])
    except Exception as e:
        return fail(f"OCR 失败: {type(e).__name__}: {e}", "降低图片分辨率后重试")


if __name__ == "__main__":
    mcp.run(transport="stdio")
