# -*- coding: utf-8 -*-
"""图区解析：图注锚定 → 300 dpi 区域渲染 → 图片 IR。

属于 layout_parser 的职责（版面分析），因此不单列 figure_parser 目录。
只处理"有图注"的图；无图注的嵌入图仅计数，不猜测裁剪区域。
"""
from __future__ import annotations

from pathlib import Path

import pymupdf

import framework_core as core

from .profile import figure_regions


def parse_document(pdf_path: str | Path, cfg: dict, ctx: core.RunContext,
                   pages: list[int] | None = None,
                   document_id: str | None = None,
                   blocks_by_page: dict[int, list] | None = None) -> list[dict]:
    """blocks_by_page：扫描件用 OCR 文本块替代文字层（{页号: [块元组]}）。"""
    p = Path(pdf_path)
    document_id = document_id or core.doc_id(p.stem.replace("文献", ""))
    src_hash = core.sha256_file(p)
    dpi = int(cfg.get("engines", {}).get("figure", {}).get("dpi", 300))
    out_dir = ctx.out_dir("figures", document_id)
    doc = pymupdf.open(str(p))
    recs = []
    try:
        for page in doc:
            no = page.number + 1
            if pages and no not in pages:
                continue
            blk = (blocks_by_page or {}).get(no)
            # OCR 文本是逐行块（20–35 字），正文判定阈值需相应下调；文字层文档仍用 40
            regions = figure_regions(page, cfg, blocks=blk,
                                     min_chars=20 if blk is not None else None)
            for i, reg in enumerate(regions, 1):
                eid = core.element_id(document_id, no, "figure", i)
                pix = page.get_pixmap(dpi=dpi, clip=pymupdf.Rect(reg["bbox"]))
                img = out_dir / f"{eid}.png"
                pix.save(str(img))
                prov = core.provenance(document_id, no, "pymupdf_figure_region",
                                       pymupdf.VersionBind, ctx.run_id, src_hash, bbox=reg["bbox"])
                rec = core.make_record(
                    eid, "figure", prov,
                    original_content=reg["text"], processed_content=None,
                    quality_status="B", review_status="pending",
                    figure_number=reg["number"], caption=reg["text"],
                    caption_bbox=reg["caption_bbox"], source_type="region_render",
                    image_path=core.rel_path(img, cfg),
                    image_size=[pix.width, pix.height],
                    confidence_extraction=0.8,
                )
                recs.append(rec)
    finally:
        doc.close()
    return recs
