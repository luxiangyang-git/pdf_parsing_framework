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


def _refine_crop(im, page, bbox: list[float], blocks: list, margin_pt: float,
                 gutter_cut: bool = False) -> tuple:
    """裁剪后处理：①把落在图区里的**段落型文字块**涂白 ②按墨迹收掉白边。

    为什么需要：图区是按"图注栏宽 + 图注上方"推断的，双栏页里图注横向跨栏时，
    框会把相邻栏的正文/参考文献一起带进来（DOC-001 p1、DOC-002 p3 实测）。
    MinerU 参数与此无关——它只给框，裁剪在本地做。

    返回 (image, 新 bbox, masked 数)；若收边后面积不足原始的 5%，退回原图。
    """
    from PIL import Image, ImageDraw, ImageOps

    W, H = im.size
    x0, y0, x1, y1 = bbox
    if x1 <= x0 or y1 <= y0 or W <= 0 or H <= 0:
        return im, bbox, 0
    sx, sy = W / (x1 - x0), H / (y1 - y0)

    masked = 0
    dr = ImageDraw.Draw(im)
    for b in blocks:
        if len(b) < 5:
            continue
        bx0, by0, bx1, by1 = b[0], b[1], b[2], b[3]
        t = (b[4] or "").strip()
        h = max(1.0, by1 - by0)
        dens = len(core.norm_ws(t)) / h
        # 段落 vs 图内文字：判据要用**块高 + 总字数**，不能只看"交叠占块宽的比例"。
        # 实测（DOC-001 p1）：
        #   相邻栏正文块 [328,66,590,318] 1391 字、高 252pt，只有 45pt 在框内 → 按宽度占比会漏遮；
        #   图内刻度行 [86,221,295,241] 60 字、高 20pt → 按"≥60 字"会误遮，把坐标轴刻度涂掉。
        # 因此：高≥60pt 且 ≥200 字且密度≥1.5 才算段落。
        if not (len(t) >= 200 and h >= 60 and dens >= 1.5):
            continue
        iw = min(bx1, x1) - max(bx0, x0)
        ih = min(by1, y1) - max(by0, y0)
        if iw < 14 or ih < 40:
            continue
        # 若该块**大部分落在图区内**，说明它是图自身的容器/包围段，不是要剔除的邻栏文字；
        # 直接涂白会把图整块抹掉（DOC-008 p1 实测：图区 330–516 被涂成 486–516 一条）。
        blk_area = max(1.0, (bx1 - bx0) * (by1 - by0))
        fig_area = max(1.0, (x1 - x0) * (y1 - y0))
        # 两个方向都要判：块自身过半在图内 → 是图的一部分；块覆盖图区过半 → 涂白就毁图
        if (iw * ih) / blk_area >= 0.5 or (iw * ih) / fig_area >= 0.5:
            continue
        dr.rectangle([(max(bx0, x0) - x0) * sx, (max(by0, y0) - y0) * sy,
                      (min(bx1, x1) - x0) * sx, (min(by1, y1) - y0) * sy],
                     fill=(255, 255, 255))     # RGB 图必须给三元组，给 255 会画成红色
        masked += 1

    gray = im.convert("L")
    ink = ImageOps.invert(gray).point(lambda v: 255 if v > 6 else 0)
    bb = ink.getbbox()
    if not bb:
        return im, bbox, masked

    # 纵向行带筛选：整页渲染时，框上/下方常粘着一行正文（DOC-001 p4 的 "steel."）。
    # 只看墨迹外接框会把那一行带上；改看**行带墨量**——孤立的一两行文字墨量极小，
    # 直接丢弃；而多联图（a/b/c 上下排列）每一联墨量都充裕，会全部保留，不会被拆散。
    Wp, Hp = ink.size
    px = ink.load()
    row_ink = []
    for yy in range(Hp):
        c = 0
        for xx in range(0, Wp, 2):          # 隔列采样，长图也够快
            if px[xx, yy]:
                c += 2
        row_ink.append(c)
    thr = max(4, int(0.01 * Wp))
    bands, cur = [], None
    for yy, c in enumerate(row_ink):
        if c >= thr:
            cur = [yy, yy, c] if cur is None else [cur[0], yy, cur[2] + c]
        elif cur is not None:
            bands.append(cur); cur = None
    if cur is not None:
        bands.append(cur)
    if bands:
        max_mass = max(b[2] for b in bands)
        keep = [b for b in bands if b[2] >= 0.08 * max_mass and b[1] - b[0] >= 4]
        if keep:
            top_px, bot_px = keep[0][0], keep[-1][1]
            # 水平方向再用该行带内的墨迹外接框
            sub = ink.crop((0, top_px, Wp, bot_px + 1))
            sb = sub.getbbox()
            if sb:
                l = min(bb[0], sb[0]); r = max(bb[2], sb[2])
                bb = (l, top_px, r, bot_px + 1)

    pad = int(round(margin_pt * sx))
    l = max(0, bb[0] - pad); t = max(0, bb[1] - pad)
    r = min(W, bb[2] + pad); btm = min(H, bb[3] + pad)

    # 竖向隔断切割：双栏页里图区右侧常粘着参考文献/正文列（DOC-002 p3 实测：3 张图 + 右侧
    # 参考文献整列）。只在满足"该列墨量很低 + 中间有真实空白"时才切，避免切掉图的右端内容。
    if gutter_cut and (bb[2] - bb[0]) > 0.35 * W:
        cols = [0] * Wp
        for xx in range(Wp):
            c = 0
            for yy in range(bb[1], min(Hp, bb[3] + 1), 3):
                if px[xx, yy]:
                    c += 3
            cols[xx] = c
        tot = sum(cols) or 1
        gap_thr = 1
        gaps, st = [], None
        for xx, c in enumerate(cols):
            if c <= gap_thr:
                st = xx if st is None else st
            elif st is not None:
                gaps.append((st, xx - 1)); st = None
        if st is not None:
            gaps.append((st, Wp - 1))
        best = None
        # 取**最靠右**的合格空白：图与参考文献之间常有"子图标签(a)(b)(c)+比例尺"这类稀疏内容，
        # 它们墨量低，按最左空白切会把标签一起切掉（DOC-002 p3 第一版实测）。
        for g0, g1 in reversed(gaps):
            if g1 - g0 < max(6, int(0.02 * W)):      # 只看≥2%毛宽的空白
                continue
            right_ink = sum(cols[g1 + 1:])
            if right_ink / tot < 0.42 and sum(cols[:g0]) / tot > 0.5:
                best = g0
                break
        if best is not None and best > bb[0] + 10:
            r = min(r, best + pad)

    if (r - l) * (btm - t) < 0.05 * W * H:
        return im, bbox, masked          # 收得太狠说明判断失误，退回原裁切
    new = im.crop((l, t, r, btm))
    new_bbox = [round(x0 + l / sx, 2), round(y0 + t / sy, 2),
                round(x0 + r / sx, 2), round(y0 + btm / sy, 2)]
    return new, new_bbox, masked


def parse_document(pdf_path: str | Path, cfg: dict, ctx: core.RunContext,
                   pages: list[int] | None = None,
                   document_id: str | None = None,
                   blocks_by_page: dict[int, list] | None = None) -> list[dict]:
    """blocks_by_page：扫描件用 OCR 文本块替代文字层（{页号: [块元组]}）。"""
    p = Path(pdf_path)
    document_id = document_id or core.doc_id(p.stem.replace("文献", ""))
    src_hash = core.sha256_file(p)
    fcfg = cfg.get("engines", {}).get("figure", {})
    dpi = int(fcfg.get("dpi", 300))
    trim = bool(fcfg.get("trim", True))
    margin_pt = float(fcfg.get("trim_margin_pt", 2.0))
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
            blocks = blk if blk is not None else [b for b in (page.get_text("blocks") or [])]
            for i, reg in enumerate(regions, 1):
                eid = core.element_id(document_id, no, "figure", i)
                pix = page.get_pixmap(dpi=dpi, clip=pymupdf.Rect(reg["bbox"]))
                img = out_dir / f"{eid}.png"
                bbox = list(reg["bbox"])
                size = [pix.width, pix.height]
                extra = {}
                if trim:
                    from PIL import Image
                    im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    im2, bbox2, masked = _refine_crop(im, page, bbox, blocks, margin_pt,
                                                     gutter_cut=bool(fcfg.get("gutter_cut", False)))
                    im2.save(img)
                    if bbox2 != bbox:
                        extra = {"bbox_before_trim": bbox, "trim_masked_blocks": masked}
                        bbox = bbox2
                        size = list(im2.size)
                else:
                    pix.save(str(img))
                prov = core.provenance(document_id, no, "pymupdf_figure_region",
                                       pymupdf.VersionBind, ctx.run_id, src_hash, bbox=bbox)
                rec = core.make_record(
                    eid, "figure", prov,
                    original_content=reg["text"], processed_content=None,
                    quality_status="B", review_status="pending",
                    figure_number=reg["number"], caption=reg["text"],
                    caption_bbox=reg["caption_bbox"], source_type="region_render",
                    image_path=core.rel_path(img, cfg),
                    image_size=size,
                    confidence_extraction=0.8,
                    **({"column_cut": True} if reg.get("column_cut") else {}),
                    **extra,
                )
                recs.append(rec)
    finally:
        doc.close()
    return recs
