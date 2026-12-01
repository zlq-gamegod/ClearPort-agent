"""生成 D6 测试样本：一份带表格的规格书 PDF + 一张扫描件 PNG。

任务卡里 doc_server 用的 `data/samples/spec.pdf` 从来不存在，这里造一份。
内容故意用玩具/材质合规的参数表——和项目主题一致，方便肉眼判断解析对不对。

跑法：python scripts/make_sample_pdf.py
"""

from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "samples"

TITLE = "Material Specification Sheet - Plastic Toys"
PARA = (
    "This specification sheet applies to plastic toys exported to the European Union "
    "and the United States. The supplier shall ensure that all materials comply with "
    "the limits listed in the table below. Test reports shall be issued by an "
    "accredited laboratory and kept for at least ten years."
)

HEADER = ["Material", "Substance", "Limit", "Basis"]
ROWS = [
    ["PVC", "Lead (Pb)", "0.01 %", "REACH Annex XVII"],
    ["ABS", "Cadmium (Cd)", "75 ppm", "EN 71-3"],
    ["Coating", "Lead (Pb)", "90 ppm", "CPSIA 16 CFR 1303"],
    ["PP", "Phthalates", "0.1 %", "REACH Annex XVII"],
]

COL_W = [110, 130, 90, 170]
ROW_H = 26


def draw_table(page: pymupdf.Page, x0: float, y0: float) -> None:
    """画一个带边框的表格（find_tables 靠线条识别，所以必须有线）。"""
    shape = page.new_shape()
    x = x0
    for w in COL_W:  # 竖线
        shape.draw_line((x, y0), (x, y0 + ROW_H * (len(ROWS) + 1)))
        x += w
    shape.draw_line((x, y0), (x, y0 + ROW_H * (len(ROWS) + 1)))
    for i in range(len(ROWS) + 2):  # 横线
        y = y0 + ROW_H * i
        shape.draw_line((x0, y), (x0 + sum(COL_W), y))
    shape.finish(color=(0, 0, 0), width=0.8)
    shape.commit()

    for r, row in enumerate([HEADER, *ROWS]):
        x = x0
        for c, cell in enumerate(row):
            page.insert_text((x + 6, y0 + ROW_H * r + 17), cell, fontsize=9)
            x += COL_W[c]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)  # A4
    page.insert_text((72, 80), TITLE, fontsize=15)
    page.insert_textbox(pymupdf.Rect(72, 95, 523, 175), PARA, fontsize=10, lineheight=1.4)
    draw_table(page, 72, 190)
    page.insert_text((72, 360), "Supplier: Acme Plastics Co., Ltd.", fontsize=9)
    page.insert_text((72, 375), "Issue date: 2026-11-20", fontsize=9)

    pdf_path = OUT / "spec.pdf"
    doc.save(pdf_path)

    # 同一页渲染成图片 → 没有文字层，专门给 ocr_image 用
    pix = page.get_pixmap(dpi=150)
    png_path = OUT / "scan.png"
    pix.save(png_path)
    doc.close()

    print(f"生成 {pdf_path}  ({pdf_path.stat().st_size / 1024:.0f} KB)")
    print(f"生成 {png_path}  ({png_path.stat().st_size / 1024:.0f} KB)")

    # 自检：文字层和表格能不能被 pymupdf 自己读回来
    with pymupdf.open(pdf_path) as d:
        text = d[0].get_text()
        tabs = d[0].find_tables()
        print(f"自检：文字 {len(text)} 字；识别到表格 {len(tabs.tables)} 个")
        for t in tabs.tables:
            print(f"  {len(t.extract())} 行 × {len(t.extract()[0])} 列，首行 {t.extract()[0]}")


if __name__ == "__main__":
    main()
