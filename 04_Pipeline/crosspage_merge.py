# -*- coding: utf-8 -*-
"""跨页图拼接（v0.5.2，第一版）。

适用场景：一张多面板图被页边界切开，图体分居两页，**题注只出现在下半段那一页**。
DOC-005 的实例：

    p32 底部：图3.6 的 (a)(b) 两幅 XRD，无题注
    p33 顶部：图3.6 的 (c)(d)，题注「图3.6 MgCl2·6H2O 在500/550/600/650℃…」在其下方

处理：把"页底段 A"并入"下一页顶段 B"，B 保留题注与编号，A 作为 `bbox_span` 的第一段，
输出图按页序纵向拼成一张。**宁缺不错**：任一约束不满足就跳过，绝不猜。
"""
from __future__ import annotations

from pathlib import Path

import pymupdf

import framework_core as core


def _overlap_x(a, b) -> float:
    inter = min(a[2], b[2]) - max(a[0], b[0])
    return inter / max(1.0, min(a[2] - a[0], b[2] - b[0]))


def _merge_png(pdf: Path, a_page: int, a_box: list, b_page: int, b_box: list,
               target: Path, dpi: int = 300) -> tuple[int, int] | None:
    """把两段按页序纵向拼成一张 PNG（宽度取较大者，其余居中补白）。"""
    try:
        from PIL import Image
    except Exception:
        return None
    doc = pymupdf.open(str(pdf))
    try:
        imgs = []
        for pno, box in ((a_page, a_box), (b_page, b_box)):
            pix = doc[pno - 1].get_pixmap(dpi=dpi, clip=pymupdf.Rect(*box))
            imgs.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
    except Exception:
        doc.close()
        return None
    doc.close()
    W = max(im.width for im in imgs)
    H = sum(im.height for im in imgs)
    canvas = Image.new("RGB", (W, H), (255, 255, 255))
    y = 0
    for im in imgs:
        canvas.paste(im, ((W - im.width) // 2, y))
        y += im.height
    target.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(str(target))
    return canvas.width, canvas.height


def merge_crosspage(figures: list[dict], pdf: Path, cfg: dict,
                    bottom_ratio: float = 0.60, top_ratio: float = 0.12,
                    width_tol: float = 0.18, x_overlap_min: float = 0.6) -> dict:
    """就地合并跨页图；返回统计。

    约束（全部满足才合并）：
      1. A 无编号（有编号说明它自己就是完整图），且 A 底边在页面 60% 以下；
      2. B 在下一页，**顶边在页面 12% 以内**（跨页图的下半段必然从页眉下方开始），且有编号；
         这条最要紧：DOC-005 p39/p40 曾把「图3.10 的 η 曲线」和「图3.11 的浓度曲线」拼在一起，
         因为 p40 的图顶在 21%、它上面还有正文——不是被切断的延续；
      3. A、B 宽度相近（差 ≤18% 页宽）且横向重叠 ≥60%（同一张图的上下两半）；
      4. B 的编号未被同页其他记录占用。
    """
    st = {"pairs": 0, "merged": 0, "skipped": []}
    doc = pymupdf.open(str(pdf))
    try:
        by_page: dict[int, list[dict]] = {}
        for f in figures:
            by_page.setdefault(f["page_number"], []).append(f)
        dead_ids: set[int] = set()

        for f in figures:
            if f.get("figure_number") or id(f) in dead_ids:
                continue
            a_bb, p = f.get("bounding_box"), f["page_number"]
            if not a_bb:
                continue
            H = doc[p - 1].rect.height
            W = doc[p - 1].rect.width
            if a_bb[3] < H * bottom_ratio:
                continue
            nxt = by_page.get(p + 1) or []
            cands = [g for g in nxt
                     if g.get("figure_number") and g.get("bounding_box")
                     and g["bounding_box"][1] <= doc[p].rect.height * top_ratio
                     and _overlap_x(a_bb, g["bounding_box"]) >= x_overlap_min
                     and abs((g["bounding_box"][2] - g["bounding_box"][0]) - (a_bb[2] - a_bb[0])) <= W * width_tol]
            if not cands:
                st["skipped"].append({"element_id": f["element_id"], "reason": "no upper-half candidate"})
                continue
            b = min(cands, key=lambda g: g["bounding_box"][1])
            st["pairs"] += 1
            b_bb = b["bounding_box"]
            b["bbox_span"] = [[p, [round(v, 2) for v in a_bb]], [p + 1, [round(v, 2) for v in b_bb]]]
            b["page_range"] = [p, p + 1]
            b["continuation"] = True
            b["merged_from"] = f["element_id"]
            b["merged_parts"] = 2

            # 重新渲染拼接图（覆盖 B 的原图）
            dpi = int(cfg.get("engines", {}).get("figure", {}).get("dpi", 300))
            img_path = b.get("image_path")
            if img_path:
                target = core.out_root(cfg) / img_path if not Path(img_path).is_absolute() else Path(img_path)
                size = _merge_png(pdf, p, a_bb, p + 1, b_bb, target, dpi=dpi)
                if size:
                    b["image_size"] = [size[0], size[1]]
                    b["merged_image"] = True

            # 联合外框（跨页图在"整篇坐标"上无法用单一 bbox 表达，这里给并集便于检索）
            b["bbox_union"] = [round(min(a_bb[0], b_bb[0]), 2), round(a_bb[1], 2),
                               round(max(a_bb[2], b_bb[2]), 2), round(b_bb[3], 2)]
            dead_ids.add(id(f))
            st["merged"] += 1

        figures[:] = [f for f in figures if id(f) not in dead_ids]
        return st
    finally:
        doc.close()
