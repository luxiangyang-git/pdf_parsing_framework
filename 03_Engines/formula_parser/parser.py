# -*- coding: utf-8 -*-
"""公式解析引擎：行尾编号锚定 + 区域截图（LaTeX 转写为可选项，默认不启用）。

说明：MinerU 只作为可选识别后端（独立环境），本引擎默认只产出"公式截图 + 编号 + bbox"，
不生成 LaTeX，避免把候选当结果（R0 结论：MinerU 符号错误不可直接入库）。
"""
from __future__ import annotations

import re
from pathlib import Path

import pymupdf

import framework_core as core

MATH_HINT = re.compile(r"[=＝≈≤≥∑∫√±×÷∂Δδλμσθ]|\^\d|_\d")


def _find_blocks(page):
    """编号锚定优先；无编号但形似公式的块只作为 math_like 候选（默认不输出）。

    已知局限（v0.1）：数学字体/分栏会把一个公式拆成多个文本块，
    本版按"每个编号一条记录"输出，块内文本可能不完整；合并需要视觉行检测，留待 R1B。
    """
    blocks = [b for b in (page.get_text("blocks", sort=True) or []) if len(b) >= 7 and b[6] == 0]
    out, seen = [], {}
    for b in blocks:
        t = (b[4] or "").strip()
        if not t:
            continue
        num = core.formula_number(t)
        kind = "numbered" if num else ("math_like" if (MATH_HINT.search(t) and "=" in t and len(t) <= 160) else None)
        if not kind:
            continue
        if num and num in seen:      # 同一编号多次出现：保留面积大者
            prev = out[seen[num]]
            if (b[2] - b[0]) * (b[3] - b[1]) > (prev[0][2] - prev[0][0]) * (prev[0][3] - prev[0][1]):
                out[seen[num]] = (b, num, kind)
            continue
        if num:
            seen[num] = len(out)
        out.append((b, num, kind))
    return out


def parse_page(page, cfg: dict, document_id: str, run_id: str, source_hash: str,
               out_dir: Path) -> list[dict]:
    dpi = int(cfg.get("engines", {}).get("formula", {}).get("dpi", 300))
    pad = float(cfg.get("engines", {}).get("formula", {}).get("pad_pt", 4))
    only_numbered = bool(cfg.get("engines", {}).get("formula", {}).get("only_numbered", True))
    out_dir.mkdir(parents=True, exist_ok=True)
    recs = []
    seq = 0
    for b, num, kind in _find_blocks(page):
        if only_numbered and not num:
            continue
        seq += 1
        eid = core.element_id(document_id, page.number + 1, "formula", seq)
        bbox = core.clamp_bbox([b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad], page.rect)
        pix = page.get_pixmap(dpi=dpi, clip=pymupdf.Rect(bbox))
        img = out_dir / f"{eid}.png"
        pix.save(str(img))
        prov = core.provenance(document_id, page.number + 1, "pymupdf_formula_anchor",
                               pymupdf.VersionBind, run_id, source_hash, bbox=bbox)
        rec = core.make_record(
            eid, "formula", prov,
            original_content=(b[4] or "").strip(), processed_content=None,
            quality_status="C", review_status="pending",
            formula_number=num, formula_type=kind,
            latex=None, image_path=core.rel_path(img, cfg),
            confidence_extraction=0.6,
        )
        recs.append(rec)
    return recs


def parse_document(pdf_path: str | Path, cfg: dict, ctx: core.RunContext,
                   pages: list[int] | None = None,
                   document_id: str | None = None) -> list[dict]:
    p = Path(pdf_path)
    document_id = document_id or core.doc_id(p.stem.replace("文献", ""))
    src_hash = core.sha256_file(p)
    out_dir = ctx.out_dir("formulas", document_id)
    doc = pymupdf.open(str(p))
    out = []
    try:
        for page in doc:
            if pages and (page.number + 1) not in pages:
                continue
            out += parse_page(page, cfg, document_id, ctx.run_id, src_hash, out_dir)
    finally:
        doc.close()
    return out


def mineru_available(cfg: dict) -> tuple[bool, str]:
    """只检查配置与路径，不在此引擎内调用 MinerU（避免隐式外部依赖）。"""
    m = cfg.get("engines", {}).get("formula", {}).get("mineru", {})
    if not m.get("enabled"):
        return False, "mineru.enabled=false"
    py = m.get("python")
    if not py or not Path(py).is_file():
        return False, f"mineru python 不存在: {py}"
    return True, "configured"
