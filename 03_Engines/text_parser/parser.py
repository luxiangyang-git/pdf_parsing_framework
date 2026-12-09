# -*- coding: utf-8 -*-
"""文本解析引擎：PyMuPDF 文字层 → 页文本 + 文本块 IR。

输出：
  - 页级记录（element_type=text），每条 = 一个文本块，带页内 char_start/char_end
  - 页文本（用于 QC 与后续定位）
"""
from __future__ import annotations

import re
from pathlib import Path

import pymupdf

import framework_core as core


def _clean_block(t: str, cfg: dict) -> str:
    t = t.replace("\x00", "")
    if cfg.get("engines", {}).get("text", {}).get("join_hyphen", True):
        t = re.sub(r"-\s*\n\s*", "-", t)
    if cfg.get("engines", {}).get("text", {}).get("join_cjk_lines", True):
        t = re.sub(r"(?<=[\u4e00-\u9fff])\n(?=[\u4e00-\u9fff])", "", t)
    return t.strip()


def parse_page(page, cfg: dict, document_id: str, run_id: str, source_hash: str,
               legacy_prefix: str = "") -> tuple[list[dict], str]:
    blocks = page.get_text("blocks", sort=True) or []
    text_blocks = [b for b in blocks if len(b) >= 7 and b[6] == 0]
    seq = 0
    records, chunks, offset = [], [], 0
    for b in text_blocks:
        raw = b[4] or ""
        cleaned = _clean_block(raw, cfg)
        if not cleaned:
            continue
        seq += 1
        eid = core.element_id(document_id, page.number + 1, "text", seq)
        chunks.append(cleaned)
        start = offset
        offset += len(cleaned) + 1
        prov = core.provenance(document_id, page.number + 1, "pymupdf_text", pymupdf.VersionBind,
                               run_id, source_hash, bbox=b[:4],
                               legacy_id=f"{legacy_prefix}block{b[5]}" if legacy_prefix else "")
        rec = core.make_record(
            eid, "text", prov, original_content=raw,
            processed_content=cleaned, quality_status="A",
            review_status="auto",
            char_start=start, char_end=start + len(cleaned),
            block_no=b[5], n_chars=len(cleaned),
            confidence_extraction=1.0,
        )
        records.append(rec)
    page_text = "\n".join(chunks)
    return records, page_text


def _assign_reading_order(records: list[dict], page_width: float) -> None:
    """给同一页的文本块写入 reading_order（建议阅读顺序，不改变文件内顺序）。

    双栏页（窄块在左右两半都存在）：先左栏自上而下，再右栏自上而下；
    单栏页：自上而下、同高按 x。仅作为下游排序依据，不做跨栏/跨页拼接。
    """
    from collections import defaultdict
    by_page = defaultdict(list)
    for r in records:
        by_page[r["page_number"]].append(r)
    for page_no, rows in by_page.items():
        narrow = [r for r in rows if (r["bounding_box"][2] - r["bounding_box"][0]) < page_width * 0.55]
        left = sum(1 for r in narrow if (r["bounding_box"][0] + r["bounding_box"][2]) / 2 < page_width / 2)
        right = len(narrow) - left
        two_col = left >= 4 and right >= 4 and min(left, right) / max(left, right) >= 0.4
        if two_col:
            key = lambda r: (0 if (r["bounding_box"][0] + r["bounding_box"][2]) / 2 < page_width / 2 else 1,
                             round(r["bounding_box"][1], 1), r["bounding_box"][0])
        else:
            key = lambda r: (round(r["bounding_box"][1], 1), r["bounding_box"][0])
        for i, r in enumerate(sorted(rows, key=key), 1):
            r["reading_order"] = i


def parse_document(pdf_path: str | Path, cfg: dict, ctx: core.RunContext,
                   pages: list[int] | None = None,
                   document_id: str | None = None) -> dict:
    """解析整篇文本。返回 {records, page_texts, meta}。

    document_id 由编排器传入；仅当未传入时才从文件名推导（外部语料文件名不一定合规）。
    """
    p = Path(pdf_path)
    document_id = document_id or core.doc_id(p.stem.replace("文献", ""))
    src_hash = core.sha256_file(p)
    doc = pymupdf.open(str(p))
    all_recs, page_texts, page_meta = [], {}, {}
    doc_width = 0.0
    try:
        doc_width = float(doc[0].rect.width) if doc.page_count else 0.0
    except Exception:
        doc_width = 0.0
    try:
        for page in doc:
            no = page.number + 1
            if pages and no not in pages:
                continue
            recs, text = parse_page(page, cfg, document_id, ctx.run_id, src_hash)
            all_recs.extend(recs)
            page_texts[no] = text
            page_meta[no] = {"chars": len(core.norm_ws(text)), "blocks": len(recs)}
        total_pages = doc.page_count
    finally:
        doc.close()
    _assign_reading_order(all_recs, doc_width or 595.0)
    return {
        "document_id": document_id,
        "source_file": p.name,
        "source_hash": src_hash,
        "page_count": total_pages,
        "records": all_recs,
        "page_texts": page_texts,
        "page_meta": page_meta,
        "parser_version": str(pymupdf.VersionBind),
    }
