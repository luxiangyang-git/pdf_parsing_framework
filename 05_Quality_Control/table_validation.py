# -*- coding: utf-8 -*-
"""表格质量校验：行宽一致、填充率、数值比、bbox 合理性、重复。

注意：这里的"token 覆盖率"是**近似代理**（单元格字符数 / 表区文本字符数），
与 R0 的 qc_coverage（PDF token ⊆ CSV）不同口径，报告中必须注明。
"""
from __future__ import annotations

import re

import framework_core as core

NUM_RE = re.compile(r"^[<>≤≥±~\-—–]?\d+(?:\.\d+)?%?$")


def validate_table(rec: dict) -> dict:
    cells = rec.get("cells") or []
    nrows = len(cells)
    widths = {len(r) for r in cells}
    flat = [c for row in cells for c in row]
    filled = [c for c in flat if c and c.strip()]
    fill = len(filled) / max(1, len(flat))
    nums = sum(1 for c in filled if NUM_RE.match(c.replace(" ", "")))
    numeric = nums / max(1, len(filled))
    bbox = rec.get("bounding_box") or [0, 0, 0, 0]
    area_ratio = ((bbox[2] - bbox[0]) * (bbox[3] - bbox[1])) / max(1.0, 595 * 842)

    issues = []
    if len(widths) > 1:
        issues.append(f"行宽不一致{sorted(widths)}")
    if nrows < 2:
        issues.append("行数<2")
    if fill < 0.5:
        issues.append(f"填充率低({fill:.2f})")
    if area_ratio > 0.85:
        issues.append("表区过大(疑整页)")
    if not rec.get("table_title"):
        issues.append("无表题")

    if not issues:
        status = "A" if fill >= 0.8 and numeric >= 0.2 else "B"
    elif fill < 0.5 or len(widths) > 1:
        status = "C"
    else:
        status = "B"

    # 内容可读性单独评级：结构对但单元格文本是 OCR 噪声时，不能因为"结构 A"就报 A
    hdr = [c.strip() for c in (cells[0] if cells else []) if c.strip()]
    header_dup = len(hdr) - len({c for c in hdr})
    mean_len = sum(len(c) for c in filled) / max(1, len(filled))
    if fill >= 0.9 and header_dup == 0 and mean_len <= 18 and numeric >= 0.2:
        content_status = "A"
    elif fill >= 0.7 and mean_len <= 24:
        content_status = "B"
    elif fill >= 0.5:
        content_status = "C"
    else:
        content_status = "D"

    return {
        "element_id": rec["element_id"], "page": rec["page_number"],
        "channel": rec.get("channel"), "n_rows": nrows, "n_cols": max(widths) if widths else 0,
        "row_width_consistent": len(widths) <= 1,
        "fill_ratio": round(fill, 3), "numeric_ratio": round(numeric, 3),
        "area_ratio": round(area_ratio, 3), "score": rec.get("score"),
        "has_title": bool(rec.get("table_title")), "issues": issues,
        "status": status, "content_status": content_status,
        "header_dup": header_dup, "mean_cell_len": round(mean_len, 1),
    }


def validate(records: list[dict]) -> dict:
    tabs = [r for r in records if r["element_type"] == "table"]
    rows = [validate_table(t) for t in tabs]
    # 重复：同页 IoU>0.5
    dup = 0
    for i in range(len(tabs)):
        for j in range(i + 1, len(tabs)):
            if tabs[i]["page_number"] == tabs[j]["page_number"] and \
                    core.bbox_iou(tabs[i].get("bounding_box"), tabs[j].get("bounding_box")) > 0.5:
                dup += 1
    by_status = {}
    for r in rows:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    by_content = {}
    for r in rows:
        by_content[r["content_status"]] = by_content.get(r["content_status"], 0) + 1
    return {
        "tables": len(tabs), "by_status": by_status, "by_content_status": by_content,
        "duplicate_pairs": dup,
        "row_width_ok_rate": round(sum(1 for r in rows if r["row_width_consistent"]) / max(1, len(rows)), 3),
        "median_fill": round(sorted([r["fill_ratio"] for r in rows])[len(rows) // 2], 3) if rows else None,
        "details": rows,
    }
