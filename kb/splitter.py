import hashlib
import re
from dataclasses import dataclass

# 层级标记：章 / 条 / 款
RE_CHAPTER = re.compile(
    r"^\s*(?:CHAPTER|PART|TITLE|ANNEX)\s+[IVXLC\d]+[A-Za-z]?\b"
    + r"|^\s*(?:第[一二三四五六七八九十百]+[章编]|附录\s*[IVXLC一二三四五六七八九十]*)"
)
RE_ARTICLE = re.compile(
    r"^\s*(?:Article|Art\.)\s*\d+[a-z]?\b|^\s*第\s*\d+[a-z]?\s*条"
)
RE_PARA = re.compile(r"^\s*(?:\d+\.|\(\d+\)|（[一二三四五六七八九十]+）)\s+")

# 中文标点后可直接切（中文句号后不带空格）；
# 英文标点要求后面真有空白才切，且用零宽断言不消耗那个空格，
# 否则 "aroma'. Moreover" 拼回去会变成 "aroma'.Moreover"，
# 顺带避免把 "0.05" 切成 "0." + "05"。
SENT_SPLIT = re.compile(r"(?<=[。！？；])\s*|(?<=[.!?;])(?=\s)")

MAX_LEN = 1200     # 超过就按句切
MIN_LEN = 60       # 小于就并入上一条


@dataclass
class Clause:
    clause_id: str
    doc_id: str
    path: str
    text: str
    version: str
    effective_from: str
    level: str = "article"


def _split_long(text: str) -> list[str]:
    """超长按句切，尾句 overlap 一句。"""
    sents = [s for s in SENT_SPLIT.split(text) if s.strip()]
    out: list[str] = []
    buf = ""
    for s in sents:
        if len(buf) + len(s) > MAX_LEN and buf:
            out.append(buf.strip())
            buf = s                      # overlap：新块以当前句开头
        else:
            buf += s
    if buf.strip():
        out.append(buf.strip())
    return out


def split_document(text: str, doc_id: str, version: str, effective_from: str) -> list[Clause]:
    # 不要 rstrip 每一行：PDF 抽取的文本大量带行尾空白（eu_reach 有 99%），
    # 删掉之后 text 就不再是原文的子串，D18 的引用反查会全部落空。
    # 首尾空白由 flush() 里的 .strip() 统一处理，它只裁两端，不影响子串性质。
    lines = text.splitlines()
    stack: list[str] = []          # 章节路径
    level = "article"
    buf: list[str] = []
    clauses: list[Clause] = []
    seen: dict[str, int] = {}

    def flush() -> None:
        nonlocal buf
        raw = "\n".join(buf).strip()
        buf = []
        if not raw:
            return
        # 太短的块并入上一条，避免"第3条"标题单独成条
        if len(raw) < MIN_LEN and clauses:
            clauses[-1].text += "\n" + raw
            return
        path = " > ".join(stack) if stack else "root"
        base = f"{doc_id}#{path}"
        seen[base] = seen.get(base, 0) + 1
        cid = base if seen[base] == 1 else f"{base}~{seen[base]}"

        pieces = _split_long(raw) if len(raw) > MAX_LEN else [raw]
        for i, piece in enumerate(pieces):
            if len(piece) < MIN_LEN and clauses:
                clauses[-1].text += "\n" + piece
                continue
            # 首块必须用 base id，后续块才加 hash。
            # 之前所有块都用 ~p{hash}，结果是 #ANNEX II 这种"可预期的引用地址"
            # 在 clauses.jsonl 里根本不存在——entity_map 想引用它只能猜 hash。
            # D18 的引用反查也会因此全部落空。
            pid = cid if i == 0 else f"{base}~p{hashlib.sha1(piece.encode()).hexdigest()[:6]}"
            clauses.append(Clause(
                clause_id=pid,
                doc_id=doc_id, path=path, text=piece,
                version=version, effective_from=effective_from, level=level,
            ))

    for ln in lines:
        if RE_CHAPTER.match(ln):
            flush(); stack = [ln.strip()]; level = "chapter"
        elif RE_ARTICLE.match(ln):
            flush(); stack = stack[:1] + [ln.strip()]; level = "article"
        elif RE_PARA.match(ln) and len(ln) < 80:
            flush(); stack = stack[:2] + [ln.strip()]; level = "para"
        else:
            buf.append(ln)

    flush()
    return clauses
