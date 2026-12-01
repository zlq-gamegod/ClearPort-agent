"""批量采集法规原文 + 生成 meta.json（US 走 eCFR API，JP 走 e-Gov API）。

用法：
    python scripts/fetch_batch.py --market us
    python scripts/fetch_batch.py --market jp
    python scripts/fetch_batch.py --market all

设计要点：
  * 清单写在下面的 US_PARTS / JP_LAWS 里，加法只是加一行。
  * 每个版本一个目录，目录名 {id}_v{版本}，同 id 不同版本靠这个区分。
  * sha256 从下载的字节直接算，不手填。
  * 已存在的目录默认跳过（--force 覆盖），避免重复下载。
  * 抓完自动跑一次 check_meta.py。
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGS = ROOT / "data" / "regs"

ECFR = "https://www.ecfr.gov/api/versioner/v1/full/{asof}/title-{title}.xml?part={part}"
EGOV_SEARCH = "https://laws.e-gov.go.jp/api/2/laws?law_title={q}&limit=5"
EGOV_LAWDATA = "https://laws.e-gov.go.jp/api/1/lawdata/{law_id}"
# EU 走 CELLAR 内容协商：celex → 载体清单(RDF) → 载体 → 文件条目(DOC_n) → 二进制
CELLAR = "http://publications.europa.eu/resource/celex/{celex}?language=eng"
EU_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

# 双版本的两个观测点：旧版 + 新版。旧版取 2020，是因为更早的日期 eCFR 没有数据。
OLD_ASOF = "2020-01-01"
NEW_ASOF = "2026-01-01"

# (title, part, category) —— 已采集过的 1303/1501 不用重复列
US_PARTS = [
    (16, "1250", "toys"),        # 玩具安全标准 ASTM F963
    (16, "1307", "toys"),        # 玩具中的违禁危险物质
    (16, "1500", "toys"),        # 危险物质与物品
    (16, "1505", "toys"),        # 电动玩具
    (16, "1510", "toys"),        # 摇铃
    (16, "1511", "toys"),        # 安抚奶嘴
    (47, "15", "electronics"),   # FCC 射频设备
    (47, "18", "electronics"),   # ISM 设备
    (21, "700", "cosmetics"),    # 化妆品通则
    (21, "701", "cosmetics"),    # 化妆品标签
    (21, "740", "cosmetics"),    # 化妆品警示语
    # —— 第二批 9 部：补齐 textiles / food_contact 两个品类 ——
    (16, "1120", "toys"),           # 实质性产品危害清单（召回依据）
    (16, "1610", "textiles"),       # 服装纺织品阻燃性
    (16, "1615", "textiles"),       # 儿童睡衣阻燃性（0–6X）
    (16, "1616", "textiles"),       # 儿童睡衣阻燃性（7–14）
    (21, "175", "food_contact"),    # 间接食品添加剂：粘合剂与涂层
    (21, "177", "food_contact"),    # 间接食品添加剂：聚合物
    (21, "73", "cosmetics"),        # 化妆品着色剂
    (21, "720", "cosmetics"),       # 化妆品成分声明
    (47, "95", "electronics"),      # 个人无线电服务（含无线充电/短距设备）
]

# (法规名, category)。name 用于检索，取命中里标题完全一致的那条
JP_LAWS = [
    ("食品衛生法", "toys"),
    ("電気用品安全法", "electronics"),
    ("有害物質を含有する家庭用品の規制に関する法律", "toys"),
    ("消費生活用製品安全法", "electronics"),
    ("毒物及び劇物取締法", "cosmetics"),
    ("資源の有効な利用の促進に関する法律", "electronics"),
]

# (CELEX, category, 短名, 正式标题)。标题手写：从 PDF 正文里抽容易被页眉页码打断，
# 而这里的官方名称是确定的，手写反而更准。
# 欧盟只取原始 OJ 文本：合并版(02xxx)在 CELLAR 里查不到，双版本实验靠美国那 22 组。
EU_ACTS = [
    ("32006R1907", "electronics", "reach",
     "Regulation (EC) No 1907/2006 concerning the Registration, Evaluation, Authorisation and Restriction of Chemicals (REACH)"),
    ("32011L0065", "electronics", "rohs",
     "Directive 2011/65/EU on the restriction of the use of certain hazardous substances in electrical and electronic equipment (RoHS)"),
    ("32012L0019", "electronics", "weee",
     "Directive 2012/19/EU on waste electrical and electronic equipment (WEEE)"),
    ("32009L0048", "toys", "toy_safety",
     "Directive 2009/48/EC on the safety of toys"),
    ("32009R1223", "cosmetics", "cosmetics_reg",
     "Regulation (EC) No 1223/2009 on cosmetic products"),
    ("32011R0010", "food_contact", "fcm_plastics",
     "Regulation (EU) No 10/2011 on plastic materials and articles intended to come into contact with food"),
    ("32011R1007", "textiles", "textile_names",
     "Regulation (EU) No 1007/2011 on textile fibre names and related labelling"),
]


def curl(url: str, timeout: int = 90) -> bytes:
    r = subprocess.run(
        ["curl", "-s", "-L", "--compressed", "-A", "Mozilla/5.0 (research)",
         "--max-time", str(timeout), url],
        capture_output=True,
    )
    return r.stdout


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_doc(rel_dir: str, body_name: str, data: bytes, meta: dict, force: bool) -> bool:
    out = REGS / rel_dir
    if out.exists() and not force:
        return False
    out.mkdir(parents=True, exist_ok=True)
    (out / body_name).write_bytes(data)
    meta = dict(meta)
    meta["sha256"] = sha256_of(data)
    (out / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return True


def title_from_xml(data: bytes) -> str:
    m = re.search(rb"<HEAD>([^<]{4,200})</HEAD>", data)
    if not m:
        return "TODO 标题"
    text = m.group(1).decode("utf-8", "ignore")
    text = html.unescape(re.sub(r"\s+", " ", text).strip())
    return text[:180]


def fetch_us(force: bool) -> list[tuple[str, str, str]]:
    """返回 (id, 目录, 状态) 的清单。"""
    results = []
    for title, part, category in US_PARTS:
        doc_id = f"us_{title}cfr_{part}"
        bodies = {}
        for asof in (OLD_ASOF, NEW_ASOF):
            url = ECFR.format(asof=asof, title=title, part=part)
            data = curl(url)
            if len(data) < 2000:
                results.append((doc_id, asof, f"失败 {len(data)}B"))
                continue
            bodies[asof] = (data, url)

        if not bodies:
            continue

        diff = "未知"
        if len(bodies) == 2:
            diff = "版本有差异" if bodies[OLD_ASOF][0] != bodies[NEW_ASOF][0] else "两版内容相同"

        for asof, (data, url) in bodies.items():
            rel = f"us/{category}/{doc_id}_v{asof}"
            meta = {
                "id": doc_id,
                "title": title_from_xml(data),
                "market": "US",
                "category": category,
                "version": f"v{asof}",
                "effective_from": asof,  # TODO 核对真实生效日
                "effective_to": "",
                "source_url": url,
                "sha256": "",
                "date_basis": "eCFR as-of 日期，仅代表该日期的现行文本，非生效日",
            }
            ok = write_doc(rel, "raw.txt", data, meta, force)
            results.append((doc_id, asof, f"{len(data)}B" + ("" if ok else " 已存在跳过")))
        results.append((doc_id, "—", diff))
    return results


def jp_resolve(name: str) -> dict | None:
    q = name.replace(" ", "%20")
    data = curl(EGOV_SEARCH.format(q=q), timeout=45)
    try:
        js = json.loads(data.decode("utf-8"))
    except Exception:
        return None
    laws = js.get("laws") or []
    if not laws:
        return None
    exact = [x for x in laws if x["revision_info"]["law_title"] == name]
    pick = (exact or laws)[0]
    info = pick["law_info"]
    rev = pick["revision_info"]
    return {
        "law_id": info["law_id"],
        "title": rev["law_title"],
        "promulgation_date": info.get("promulgation_date"),
        "enforcement_date": (rev.get("amendment_enforcement_date") or "")[:10] or None,
    }


def fetch_jp(force: bool) -> list[tuple[str, str, str]]:
    results = []
    for name, category in JP_LAWS:
        info = jp_resolve(name)
        if not info:
            results.append((name, "-", "检索失败，跳过"))
            continue
        data = curl(EGOV_LAWDATA.format(law_id=info["law_id"]), timeout=120)
        if len(data) < 2000:
            results.append((info["law_id"], "-", f"下载失败 {len(data)}B"))
            continue
        eff = info["enforcement_date"] or info["promulgation_date"] or "TODO"
        rel = f"jp/{category}/jp_{info['law_id']}_v2026-11"
        meta = {
            "id": f"jp_{info['law_id']}",
            "title": info["title"],
            "market": "JP",
            "category": category,
            "version": "v2026-11",
            "effective_from": eff,
            "effective_to": "",
            "source_url": EGOV_LAWDATA.format(law_id=info["law_id"]),
            "sha256": "",
            "date_basis": "最新改正的施行日；无改正时退回公布日",
        }
        ok = write_doc(rel, "raw.txt", data, meta, force)
        results.append((info["law_id"], info["title"][:24], f"{len(data)}B" + ("" if ok else " 已存在跳过")))
    return results


# ---------------- 欧盟：CELLAR 内容协商 ----------------
# 三次请求的链路（少一步都拿不到正文，这是实测出来的）：
#   1. celex?language=eng + Accept-Language → 载体清单（RDF，几 KB）
#   2. 载体地址（如 ...ENG.xhtml）            → 文件条目（RDF，指向 DOC_1）
#   3. .../DOC_1                              → 真正的二进制
# 直接对 celex 要 xhtml 会 400：有些法令根本没有 xhtml 载体，只有 pdf。


def _eu_curl(url: str, extra: list[str] | None = None, timeout: int = 150) -> bytes:
    cmd = ["curl", "-s", "-L", "--compressed", "-A", EU_UA, "--max-time", str(timeout)]
    if extra:
        cmd += extra
    cmd.append(url)
    return subprocess.run(cmd, capture_output=True).stdout


def eu_manifestations(celex: str) -> list[str]:
    """返回该 CELEX 英文版的载体地址，xhtml 优先，其次 pdf。"""
    s = _eu_curl(CELLAR.format(celex=celex), ["-H", "Accept-Language: eng"]).decode("utf-8", "ignore")
    urls = re.findall(r'rdf:resource="([^"]+\.ENG\.(?:xhtml|pdfa1a|pdf))"', s)
    rank = {"xhtml": 0, "pdfa1a": 1, "pdf": 2}
    return sorted(set(urls), key=lambda u: rank.get(u.rsplit(".", 1)[-1], 9))


def eu_fetch_bytes(manifest: str) -> bytes:
    """载体地址先返回一层 RDF（指向 DOC_n 条目），再取二进制。"""
    data = _eu_curl(manifest, timeout=300)
    if data[:400].lstrip().startswith(b"<rdf:RDF"):
        items = re.findall(r'rdf:resource="([^"]*/DOC_\d+)"', data.decode("utf-8", "ignore"))
        if items:
            return _eu_curl(items[0], timeout=300)
    return data


def pdf_to_text(data: bytes) -> str:
    import io

    from pypdf import PdfReader

    return "\n".join((page.extract_text() or "") for page in PdfReader(io.BytesIO(data)).pages)


def html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", raw)
    txt = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    txt = re.sub(r"[ \t\u00a0]+", " ", txt)
    return re.sub(r"\n\s*\n+", "\n\n", txt).strip()


def oj_date(text: str) -> str | None:
    """行政公报页眉形如「30.12.2006 EN Official Journal ...」，取前 4000 字里第一个日期。"""
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", text[:4000])
    if not m:
        return None
    d, mo, y = m.groups()
    return f"{y}-{int(mo):02d}-{int(d):02d}"


def fetch_eu(force: bool) -> list[tuple[str, str, str]]:
    results = []
    for celex, category, slug, title in EU_ACTS:
        doc_id = f"eu_{slug}"
        out = REGS / "eu" / category / doc_id
        if out.exists() and not force:
            results.append((doc_id, celex, "已存在跳过"))
            continue

        manifests = eu_manifestations(celex)
        if not manifests:
            results.append((doc_id, celex, "找不到载体"))
            continue

        src_kind = manifests[0].rsplit(".", 1)[-1]
        raw = eu_fetch_bytes(manifests[0])
        if len(raw) < 5000:
            results.append((doc_id, celex, f"下载失败 {len(raw)}B"))
            continue

        if raw[:4] == b"%PDF":
            text, ext = pdf_to_text(raw), "pdf"
        else:
            text, ext = html_to_text(raw.decode("utf-8", "ignore")), "html"

        if len(text) < 2000:
            results.append((doc_id, celex, f"抽不出文字（{len(text)} 字），疑似扫描件，弃用"))
            continue

        out.mkdir(parents=True, exist_ok=True)
        (out / f"raw.{ext}").write_bytes(raw)          # 保留原文，供溯源
        (out / "raw.txt").write_text(text, encoding="utf-8")   # D3 只读这个

        eff = oj_date(text) or "1970-01-01"
        meta = {
            "id": doc_id,
            "title": title,
            "market": "EU",
            "category": category,
            "version": f"v{eff[:4]}",
            "effective_from": eff,
            "effective_to": "",
            "source_url": CELLAR.format(celex=celex),
            "sha256": hashlib.sha256((out / "raw.txt").read_bytes()).hexdigest(),
            "date_basis": f"OJ 公布日（取自正文页眉）；raw.txt 由 raw.{ext} 抽取，原文保留",
            "celex": celex,
        }
        (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        results.append((doc_id, celex, f"{src_kind} → {len(text)} 字"))
    return results


def rename_legacy_dirs() -> None:
    """把早先采集的 us_*_v2020 目录改成 us_*_v2020-01-01，和批量脚本保持一致。"""
    for d in (REGS / "us").rglob("*_v20*"):
        if not d.is_dir() or re.search(r"_v\d{4}-\d{2}-\d{2}$", d.name):
            continue
        target = d.with_name(d.name + "-01-01")
        if not target.exists():
            d.rename(target)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["us", "jp", "eu", "all"], default="all")
    ap.add_argument("--force", action="store_true", help="覆盖已存在的目录")
    args = ap.parse_args()

    rename_legacy_dirs()

    rows: list[tuple[str, str, str]] = []
    if args.market in ("us", "all"):
        print("== 美国 eCFR ==")
        rows += fetch_us(args.force)
    if args.market in ("jp", "all"):
        print("== 日本 e-Gov ==")
        rows += fetch_jp(args.force)
    if args.market in ("eu", "all"):
        print("== 欧盟 CELLAR ==")
        rows += fetch_eu(args.force)

    print(f"\n处理记录 {len(rows)} 条")
    for a, b, c in rows:
        print(f"  {a:<22} {b:<12} {c}")

    print("\n== 运行验收 ==")
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_meta.py")]
    ).returncode


if __name__ == "__main__":
    sys.exit(main())
