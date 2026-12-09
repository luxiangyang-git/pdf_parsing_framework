# -*- coding: utf-8 -*-
"""导出人工审核单（Excel）：19 行草稿 × 三列勾选（通过/存疑/删除）。

设计取舍：
  - **审核单不含 `cells_json`**：那一列是几 KB 的二维数组，手工编辑必然碰坏。
    审核单只放"人要判断的信息"，结论用编号回写（见 build_annotations.py）。
  - 三列勾选而不是一列下拉：你要的是"通过/存疑/删除"三列，勾错的容错也更好
    （两个 Y 会被 build 脚本拦下）。
  - 编号列是唯一关联键，改行序不影响回写。

用法：
  python 06_Benchmark/make_review_sheet.py
"""
from __future__ import annotations

import csv
import io
from pathlib import Path

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = Path(__file__).resolve().parents[1]
GT = ROOT / "06_Benchmark" / "ground_truth"
DRAFT = GT / "annotations_draft.csv"
OUT_XLSX = GT / "review_sheet.xlsx"
OUT_CSV = GT / "review_sheet.csv"

# 已知问题预填（仅提示，需人工复核后自行勾选）
HINTS = {
    15: "表框/列数对，但 MinerU 出网格时行列错位（19.05 与 13.64 并成一格）→ 建议存疑",
    10: "图1-2 上边界吃了 3 行正文（MinerU 划块），左右已修 → 可接受则通过",
    12: "上一轮反馈“框小了”，已按 ΔG 标签与 τ 轴扩到 [163.2,87.5,429,304] → 复核",
}

HEADERS = ["编号", "文档", "页", "类型", "内容（编号+题注）", "结构",
           "核对图", "通过", "存疑", "删除", "备注"]
WIDTHS = [6, 11, 6, 9, 62, 8, 26, 7, 7, 7, 52]


def main() -> None:
    rows = list(csv.DictReader(io.open(DRAFT, encoding="utf-8-sig")))
    if not rows:
        raise SystemExit(f"草稿为空：{DRAFT}")

    wb = Workbook()
    ws = wb.active
    ws.title = "审核单"

    head_fill = PatternFill("solid", fgColor="1F4E79")
    thin = Side(style="thin", color="BFBFBF")
    for c, h in enumerate(HEADERS, 1):
        cell = ws.cell(row=1, column=c, value=h)
        cell.font = Font(bold=True, color="FFFFFF", size=11)
        cell.fill = head_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)
        ws.column_dimensions[cell.column_letter].width = WIDTHS[c - 1]
    ws.row_dimensions[1].height = 30

    seen_page = set()
    for i, r in enumerate(rows, 1):
        page = int(r["page_number"])
        key = (r["document_id"], page)
        png = "" if key in seen_page else f"{r['document_id']}_p{page:03d}_overlay.png"
        seen_page.add(key)
        size = f"{r['n_rows']}×{r['n_cols']}" if r["n_rows"] else "—"
        content = " ".join((r["content"] or "").split())
        vals = [i, r["document_id"], page, r["element_type"], content, size, png,
                "", "", "", HINTS.get(i, "")]
        for c, v in enumerate(vals, 1):
            cell = ws.cell(row=i + 1, column=c, value=v)
            cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)
            cell.alignment = Alignment(vertical="top", wrap_text=(c == 5),
                                       horizontal="center" if c in (1, 2, 3, 4, 6, 8, 9, 10) else "left")
            if c in (8, 9, 10):
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
        ws.row_dimensions[i + 1].height = 30 if len(content) < 40 else 46

    last = len(rows) + 1
    dv = DataValidation(type="list", formula1='"Y"', allow_blank=True, showDropDown=False)
    dv.error = "只能填 Y 或留空"
    dv.errorTitle = "填写错误"
    ws.add_data_validation(dv)
    for col in ("H", "I", "J"):
        dv.add(f"{col}2:{col}{last}")
    # 勾选后的配色：通过=绿、存疑=黄、删除=红
    for col, color in (("H", "C6EFCE"), ("I", "FFEB9C"), ("J", "FFC7CE")):
        ws.conditional_formatting.add(
            f"{col}2:{col}{last}",
            CellIsRule(operator="equal", formula=['"Y"'], fill=PatternFill("solid", fgColor=color)))

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:K{last}"

    # ---- 说明页 ----
    ws2 = wb.create_sheet("填写说明")
    ws2.column_dimensions["A"].width = 4
    ws2.column_dimensions["B"].width = 96
    lines = [
        ("h", "怎么填"),
        ("p", "1) 每行在【通过 / 存疑 / 删除】里**只填一个 Y**，其余留空（下拉可选，也可手打）。"),
        ("p", "2) 通过 = 框位置对、内容对；存疑 = 位置对但你判断不了内容（如 OCR 错位）；"),
        ("p", "   删除 = 这条根本不该存在（框到正文/重复/误检）。"),
        ("p", "3) 备注列可写理由，会原样写进 annotations.csv 的 note 字段。"),
        ("p", "4) 保存后运行：python 06_Benchmark/build_annotations.py"),
        ("p", "   它会校验“每行恰好一个 Y”，并生成 annotations.csv（cells_json 原样保留）。"),
        ("p", ""),
        ("h", "为什么审核单里没有表格内容（cells_json）"),
        ("p", "那一列是几 KB 的二维 JSON，在 Excel 里改极易破坏引号与逗号。审核单只放判断依据，"),
        ("p", "结论按【编号】回写到 annotations.csv，原始网格不动。"),
        ("p", ""),
        ("h", "三列在指标里的含义"),
        ("p", "通过 → status=specific，正常计入 P/R/F1 与单元格准确率"),
        ("p", "存疑 → status=unclear，不计入指标，但会“认领”对应预测，不冤枉它变成误检"),
        ("p", "删除 → 该行不进 GT；若框架仍检出它，就计为一次误检（FP），这是应该的"),
    ]
    for i, (kind, text) in enumerate(lines, 1):
        cell = ws2.cell(row=i, column=2, value=text)
        if kind == "h":
            cell.font = Font(bold=True, size=12, color="1F4E79")
            ws2.row_dimensions[i].height = 24
        else:
            cell.font = Font(size=11)
        cell.alignment = Alignment(wrap_text=True, vertical="top")

    wb.save(OUT_XLSX)

    # 同时导一份 CSV（无 Excel 时可用；格式与 xlsx 相同）
    with open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADERS)
        seen_page.clear()
        for i, r in enumerate(rows, 1):
            page = int(r["page_number"])
            key = (r["document_id"], page)
            png = "" if key in seen_page else f"{r['document_id']}_p{page:03d}_overlay.png"
            seen_page.add(key)
            size = f"{r['n_rows']}×{r['n_cols']}" if r["n_rows"] else "—"
            w.writerow([i, r["document_id"], page, r["element_type"],
                        " ".join((r["content"] or "").split()), size, png,
                        "", "", "", HINTS.get(i, "")])

    print(f"审核单 -> {OUT_XLSX}  （{len(rows)} 行）")
    print(f"CSV 版 -> {OUT_CSV}")
    print("填完保存，运行：python 06_Benchmark/build_annotations.py")


if __name__ == "__main__":
    main()
