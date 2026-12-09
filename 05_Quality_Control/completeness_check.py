# -*- coding: utf-8 -*-
"""完整性检查：页覆盖、对象计数、图注 vs 提取缺口。"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

import framework_core as core


def check(document_id: str, profile: dict, records: list[dict],
          page_texts: dict[int, str]) -> dict:
    pages = int(profile.get("page_count", 0))
    pages_with_text = sum(1 for t in page_texts.values() if core.norm_ws(t))
    counts = Counter(r["element_type"] for r in records)
    cap_t = int(profile.get("caption_count", {}).get("table", 0))
    cap_f = int(profile.get("caption_count", {}).get("figure", 0))
    # 扫描件没有文字层，画像阶段（PyMuPDF）数不到任何图注 → cap_* 恒为 0，
    # 于是 25 张真表会被报成 "TABLE_OVERCOUNT：提取表数 25 多于表注 0"。
    # 这里用"记录里实际带表号/图号的条数"兜底，两者取大。
    if cap_t == 0:
        cap_t = sum(1 for r in records if r["element_type"] == "table" and r.get("table_number"))
    if cap_f == 0:
        cap_f = sum(1 for r in records if r["element_type"] == "figure" and r.get("figure_number"))

    issues = []
    if pages_with_text < pages:
        issues.append({"code": "TEXT_PAGE_GAP", "level": "warn",
                       "detail": f"{pages - pages_with_text}/{pages} 页无文本"})
    if cap_t and counts.get("table", 0) < cap_t:
        issues.append({"code": "TABLE_CAPTION_GAP", "level": "warn",
                       "detail": f"表注 {cap_t} 个，提取 {counts.get('table', 0)} 张"})
    if cap_f and counts.get("figure", 0) < cap_f:
        issues.append({"code": "FIGURE_CAPTION_GAP", "level": "warn",
                       "detail": f"图注 {cap_f} 个，提取 {counts.get('figure', 0)} 张"})
    if counts.get("table", 0) > cap_t + 2:
        issues.append({"code": "TABLE_OVERCOUNT", "level": "info",
                       "detail": f"提取表数 {counts.get('table', 0)} 多于表注 {cap_t}，可能含无表题表"})
    if pages_with_text == 0:
        issues.append({"code": "NO_TEXT", "level": "error", "detail": "全篇无文本，需要 OCR"})

    return {
        "document_id": document_id,
        "pages": pages,
        "pages_with_text": pages_with_text,
        "page_coverage": round(pages_with_text / max(1, pages), 3),
        "text_chars": sum(len(core.norm_ws(t)) for t in page_texts.values()),
        "counts": dict(counts),
        "captions": {"table": cap_t, "figure": cap_f},
        "issues": issues,
        "status": "A" if not [i for i in issues if i["level"] in {"error", "warn"}] else "C",
    }


def from_ir(document_id: str, ir_path: str | Path, profile_path: str | Path | None = None) -> dict:
    """离线复查：从已写出的 IR 与 profile 复算完整性。"""
    import json
    recs = core.read_jsonl(ir_path)
    prof = json.loads(Path(profile_path).read_text(encoding="utf-8")) if profile_path and Path(profile_path).is_file() else {}
    page_texts = {}
    for r in recs:
        if r["element_type"] == "text":
            page_texts[r["page_number"]] = page_texts.get(r["page_number"], "") + (r.get("processed_content") or "")
    return check(document_id, prof, recs, page_texts)
