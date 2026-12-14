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


def _trim_to_formula_row(im, expect=None, keep_all=False):
    """把图纵向收到"墨量最大的那一行带"。

    框按文本行 bbox ± pad 得出，但相邻行的升部/降部会落进 pad 区域
    （DOC-007 p3 实测：33pt 高的图里出现 3 条墨迹带 = 上式降部 + 公式 + 下式升部）。
    公式是单行内容，取墨量最大的一带即可把它切干净。
    """
    try:
        import numpy as np
        from PIL import Image
    except Exception:
        return im
    a = np.array(im.convert("L"))
    rows = (a < 128).sum(axis=1)
    W = a.shape[0]
    bands, cur = [], None
    for i, c in enumerate(rows):
        if c > 0:
            cur = [i, i] if cur is None else [cur[0], i]
        elif cur:
            bands.append(cur); cur = None
    if cur:
        bands.append(cur)
    if keep_all and bands:
        # 分式/矩阵等纵向堆叠的公式：保留窗口内所有墨迹带，只按外接框裁
        top = max(0, bands[0][0] - 3); bot = min(im.size[1], bands[-1][1] + 3)
        return im.crop((0, top, im.size[0], bot))
    if len(bands) <= 1:
        return im
    if expect is not None:
        # 与"预期行"重叠最多的一带才是公式本体：box 来自行 bbox（含行距），
        # 相邻行的字头/字脚会落进来，按墨量取最大会选错行（DOC-007 (1) 实测选成 (2)）。
        best = max(bands, key=lambda b: max(0, min(b[1], expect[1]) - max(b[0], expect[0])))
    else:
        best = max(bands, key=lambda b: rows[b[0]:b[1] + 1].sum())
    m = 3
    top = max(0, best[0] - m); bot = min(im.size[1], best[1] + m)
    sub = np.array(im.crop((0, top, im.size[0], bot)))
    cols = (np.array(Image.fromarray(sub).convert("L")) < 128).sum(axis=0)
    nz = [i for i, c in enumerate(cols) if c > 0]
    if not nz:
        return im.crop((0, top, im.size[0], bot))
    l = max(0, nz[0] - 6); r = min(im.size[0], nz[-1] + 7)
    return im.crop((l, top, r, bot))


def _edge_ink(im) -> tuple[bool, float]:
    """判断收边后是否仍被"切"：顶/底行还有墨迹，说明内容越过框外。
    返回 (是否被切, 触边墨迹的横向占比)。"""
    try:
        import numpy as np
        from PIL import Image
    except Exception:
        return False, 0.0
    a = np.array(im.convert("L"))
    if a.size == 0:
        return False, 0.0
    h, w = a.shape
    top = (a[0] < 128)
    bot = (a[h - 1] < 128)
    wide = max(top.sum(), bot.sum()) / max(1, w)
    return bool(top.any() or bot.any()), wide


def _expand_for_stacked(im, page, bbox, dpi, pad_up: float = 34.0, pad_dn: float = 24.0):
    """分式/矩阵：内容纵向堆叠，单行带只截到中间一行。

    做法：把框向上/下扩一段后重新渲染，再按"全部墨迹带"裁。
    前提是"当前确实被切"（顶/底行有墨）且触边墨迹不是整行宽（整行宽=正文，不能扩）。
    """
    import pymupdf as _mu
    from PIL import Image as _Img
    new = core.clamp_bbox([bbox[0], bbox[1] - pad_up, bbox[2], bbox[3] + pad_dn], page.rect)
    pix = page.get_pixmap(dpi=dpi, clip=_mu.Rect(new))
    im2 = _Img.frombytes("RGB", (pix.width, pix.height), pix.samples)
    return _trim_to_formula_row(im2, None, keep_all=True), new


def _fraction_bar(page, box) -> list[float] | None:
    """找框内的"分数线"：细而短、且落在框的纵向范围内、位于框内左侧的矢量横线。

    分式（如 (14) `X = 分子/分母`）的横线不是文字对象，靠 line 合并永远抓不到；
    分子/分母又分处上下两行，单行带一裁就把它们切掉。
    """
    try:
        for dr in page.get_drawings():
            r = dr["rect"]
            if r.height > 4 or r.width < 15 or r.width > 200:
                continue
            if not (box[1] - 4 <= r.y0 <= box[3] + 4):
                continue
            if r.x0 < box[0] - 6 or r.x0 > box[2]:
                continue
            return [r.x0, r.y0, r.x1, r.y1]
    except Exception:
        return None
    return None


def _ink_stats(im) -> tuple[int, int]:
    """返回 (墨迹带数量, 墨迹像素数)。用于"分式版是否真的更好"的客观比较。"""
    try:
        import numpy as np
    except Exception:
        return 1, 0
    a = np.array(im.convert("L"))
    ink = a < 128
    rows = ink.sum(axis=1)
    bands, cur = 0, False
    for c in rows:
        if c > 0 and not cur:
            bands += 1; cur = True
        elif c == 0:
            cur = False
    return bands, int(ink.sum())


def _crop_math_region(im, x_lo: int, x_hi: int, margin: int = 8):
    """分式专用：只保留**横向落在分数线范围内**的墨迹带。

    直接 keep_all 会把"式中：…"这类解释行一起卷进来（它的墨迹越过分数线右端），
    而分子/分母的墨迹都在线宽之内——用横向归属就能把两者分开。
    """
    try:
        import numpy as np
    except Exception:
        return im
    a = np.array(im.convert("L"))
    ink = a < 128
    rows = ink.sum(axis=1)
    bands, cur = [], None
    for i, c in enumerate(rows):
        if c > 0:
            cur = [i, i] if cur is None else [cur[0], i]
        elif cur:
            bands.append(cur); cur = None
    if cur:
        bands.append(cur)
    keep = []
    for b0, b1 in bands:
        cols = ink[b0:b1 + 1].sum(axis=0)
        nz = np.nonzero(cols)[0]
        if len(nz) == 0:
            continue
        if nz[0] >= x_lo - margin and nz[-1] <= x_hi + margin:
            keep.append([b0, b1])
        elif cols[nz].sum() and (cols[max(0, x_lo - margin):x_hi + margin].sum() /
                                 max(1, cols.sum())) > 0.6:
            keep.append([b0, b1])          # 墨量主要在线内，也算
    if not keep:
        return im
    top = max(0, keep[0][0] - 3); bot = min(im.size[1], keep[-1][1] + 3)
    sub = np.array(im.crop((0, top, im.size[0], bot)).convert("L")) < 128
    cols = sub.sum(axis=0); nz = [i for i, c in enumerate(cols) if c > 0]
    l = max(0, nz[0] - 4) if nz else 0
    r = min(im.size[0], nz[-1] + 5) if nz else im.size[0]
    return im.crop((l, top, r, bot))


def _bar_candidates(page, nb, box) -> list[list[float]]:
    """分数线候选：短而细的矢量横线，纵向落在编号行内、横向位于公式正文与编号之间。"""
    out = []
    try:
        for dr in page.get_drawings():
            r = dr["rect"]
            if r.height > 3 or r.width < 18 or r.width > 200:
                continue
            cy = (r.y0 + r.y1) / 2
            if not (nb[1] - 2 <= cy <= nb[3] + 2):
                continue
            if r.x1 < box[0] + 5 or r.x0 > nb[0]:
                continue
            out.append([r.x0, r.y0, r.x1, r.y1])
    except Exception:
        return []
    return out


def _stacked_bbox(box, nb, lines, bar) -> list[float] | None:
    """按分数线补齐分子/分母的外接框；**结构不成立就返回 None（调用方保持原框）**。

    校验条件（缺一不可，宁可退回当前结果，也不产出更差的图）：
      · 线宽 18–200pt，纵向在编号行内
      · 分子/分母各有 1–3 行，且这些行的横向范围**不超出线宽太多**（表格行的文字会比短横线宽得多，借此排除表格线）
      · 与线横向重叠 ≥ 线宽的 50%
      · 合并后高度 ≤ 原框高度 × 1.9
    """
    bw = bar[2] - bar[0]
    if bw <= 0:
        return None

    def side(lo, hi):
        got = []
        for ln in lines:
            b = ln["bbox"]
            if not (b[1] >= lo and b[3] <= hi):
                continue
            ov = min(b[2], bar[2]) - max(b[0], bar[0])
            if ov < 0.5 * bw:
                continue
            if b[0] < bar[0] - 12 or b[2] > bar[2] + 12:
                continue
            got.append(b)
        return got

    # 上下标会让行框越过分数线几个 pt，纵向阈值放到 ±6；横向仍要求不超出线宽（这才是排除表格行的关键判据）
    num = side(bar[1] - 28, bar[1] + 6)
    den = side(bar[1] - 6, bar[1] + 28)
    if not num or not den or len(num) > 3 or len(den) > 3:
        return None
    bb = [min([box[0], bar[0]] + [b[0] for b in num + den]),
          min([box[1]] + [b[1] for b in num]),
          max([box[2], bar[2]] + [b[2] for b in num + den]),
          max([box[3]] + [b[3] for b in den])]
    if (bb[3] - bb[1]) > 1.9 * max(1.0, box[3] - box[1]):
        return None
    return bb


def _iter_lines(page):
    """按**行**取文本，而不是按块。

    旧实现用 `get_text("blocks")`：一个块常含 2–5 行（正文 + 公式 + 下一行正文），
    框就必然盖住邻行（DOC-007 p3 的 (1)–(5) 实测：EQ01 框住了上面三行正文）。
    """
    d = page.get_text("dict", sort=True)
    out = []
    for blk in d.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            spans = [s for s in (ln.get("spans") or []) if (s.get("text") or "").strip()]
            if not spans:
                continue
            out.append({"bbox": list(ln["bbox"]),
                        "text": "".join(s["text"] for s in spans).strip(),
                        "spans": spans})
    out.sort(key=lambda l: (round(l["bbox"][1], 1), l["bbox"][0]))
    return out


def _row_bands(lines: list[dict], tol: float = 6.0, gap_max: float = 22.0) -> list[dict]:
    """把碎片行切成"视觉行带 × 横向单元"。

    PDF 里一个公式常被拆成多个 line 对象（`SiO2` / `→` / `MgO` 各一条），按单行取框
    只框到一个碎片；按块取框又盖住上下正文。而双栏页里，左栏公式和右栏正文可能
    同处一个 y 带 —— 若不按横向间隙再切一刀，band 文本会以右栏内容结尾，
    行尾编号就识别不到（DOC-007 p7 的 (6)(7)、p10 的 (11) 就这么丢的）。
    """
    items = sorted(lines, key=lambda l: l["bbox"][1])
    bands, cur = [], []
    for ln in items:
        if not cur:
            cur = [ln]
            continue
        if abs(ln["bbox"][1] - cur[0]["bbox"][1]) <= tol:
            cur.append(ln)
        else:
            bands.append(cur); cur = [ln]
    if cur:
        bands.append(cur)

    out = []
    for band in bands:
        band = sorted(band, key=lambda l: l["bbox"][0])
        cells, cell = [], [band[0]]
        for ln in band[1:]:
            if ln["bbox"][0] - max(x["bbox"][2] for x in cell) > gap_max:
                cells.append(cell); cell = [ln]
            else:
                cell.append(ln)
        cells.append(cell)
        # 孤立编号（只有"(6)"这种）：贴回同带左侧最近的单元，并扩展其边框
        merged = []
        for c in cells:
            t = " ".join(x["text"] for x in c).strip()
            if re.fullmatch(r"[\(（]\s*\d{1,2}(?:\s*[-–—.．]\s*\d{1,2}){0,2}\s*[\)）]", t) and merged:
                prev = merged[-1]
                prev["lines"].extend(c)
                prev["bbox"] = [min(prev["bbox"][0], c[0]["bbox"][0]),
                                min(prev["bbox"][1], c[0]["bbox"][1]),
                                max(prev["bbox"][2], max(x["bbox"][2] for x in c)),
                                max(prev["bbox"][3], max(x["bbox"][3] for x in c))]
                prev["text"] = (prev["text"] + " " + t).strip()
            else:
                merged.append({"bbox": [min(x["bbox"][0] for x in c), min(x["bbox"][1] for x in c),
                                        max(x["bbox"][2] for x in c), max(x["bbox"][3] for x in c)],
                               "lines": list(c),
                               "text": t})
        out.extend(merged)
    return out


def _bbox_without_number(band: dict) -> list[float]:
    """行带末尾的编号若远离公式正文（间距 >30pt），框只到公式正文，避免横向拉一条长条。"""
    bb = list(band["bbox"])
    ls = band["lines"]
    if len(ls) >= 2 and core.FORMULA_NO_RE.search(ls[-1]["text"].strip() or ""):
        prev = ls[-2]["bbox"]
        if ls[-1]["bbox"][0] - prev[2] > 30:
            bb[2] = prev[2]
    return bb


NUM_ONLY = re.compile(r"^[\(（]\s*\d{1,2}(?:\s*[-–—.．]\s*\d{1,2}){0,2}\s*[\)）]$")


def _find_formulas(page):
    """以**行尾编号行**为锚定位公式。

    为什么不用"行带文本以编号结尾"来判定：双栏页里编号常紧贴右栏正文
    （DOC-007 p7：编号 x=225–245，右栏起点 x=262，间隙仅 17pt），
    一合并文本就变成"…(6) 右栏正文…"，末尾不再是编号，于是整式被丢弃。

    现在：先找出所有"只含编号"的行，再取它**左侧、同一高度**的碎片行合并为框。
    """
    lines = _iter_lines(page)
    # 两种锚：①独立编号行（(6) 这种被排到右页边）②行尾带编号（公式与编号同一行，如 (9)）
    nums = [ln for ln in lines
            if NUM_ONLY.match(ln["text"].strip()) or core.formula_number(ln["text"])]
    out, seen = [], {}
    for num_ln in nums:
        nb = num_ln["bbox"]
        cy = (nb[1] + nb[3]) / 2
        parts = []
        for ln in lines:
            if ln is num_ln:
                continue
            b = ln["bbox"]
            if b[2] > nb[0] + 2:                      # 必须在编号左侧
                continue
            if b[0] < nb[0] - 300:                    # 太远（跨栏）不算
                continue
            # 按**上边缘**对齐：行内下标/上标会让中心线偏移，按中心距会把下一行拉进来
            if abs(b[1] - nb[1]) > 6:
                continue
                continue
            parts.append(ln)
        if not parts:
            continue
        box = [min(x["bbox"][0] for x in parts), min(x["bbox"][1] for x in parts),
               max(x["bbox"][2] for x in parts), max(x["bbox"][3] for x in parts)]
        num = core.formula_number(num_ln["text"])
        if not num:
            continue
        # 锚行自身也可能带着公式片段（行尾编号的情形），把它自己也算进去，
        # 但排除挂在最右侧的编号本身：用 span 级判断（见 _bbox_without_number）
        if not NUM_ONLY.match(num_ln["text"].strip()):
            own = [x for x in num_ln["spans"]]
            if len(own) >= 2:
                txt_wo = "".join(x["text"] for x in own[:-1]).strip()
                if txt_wo:
                    ob = [min(x["bbox"][0] for x in own[:-1]), min(x["bbox"][1] for x in own[:-1]),
                          max(x["bbox"][2] for x in own[:-1]), max(x["bbox"][3] for x in own[:-1])]
                    box = [min(box[0], ob[0]), min(box[1], ob[1]),
                           max(box[2], ob[2]), max(box[3], ob[3])]
        text = " ".join(x["text"] for x in sorted(parts, key=lambda l: l["bbox"][0])) + " " + num_ln["text"]
        # 编号与正文间距 >30pt 时，框只到正文（编号仍记在 formula_number）
        if nb[0] - box[2] <= 30:
            box[2] = max(box[2], nb[2])
        if num in seen:
            old = out[seen[num]][0]
            if (box[2] - box[0]) * (box[3] - box[1]) > (old[2] - old[0]) * (old[3] - old[1]):
                out[seen[num]] = (box, num, "numbered", text)
            continue
        seen[num] = len(out)
        out.append((box, num, "numbered", text))

    if not seen:
        # 兜底：无编号页保持旧行为（仅当 only_numbered=False 时才会用到）
        for band in _row_bands(lines):
            t = band["text"]
            if MATH_HINT.search(t) and "=" in t and len(t) <= 160:
                out.append((band["bbox"], None, "math_like", t))
    return out


def parse_page(page, cfg: dict, document_id: str, run_id: str, source_hash: str,
               out_dir: Path) -> list[dict]:
    dpi = int(cfg.get("engines", {}).get("formula", {}).get("dpi", 300))
    pad = float(cfg.get("engines", {}).get("formula", {}).get("pad_pt", 4))
    only_numbered = bool(cfg.get("engines", {}).get("formula", {}).get("only_numbered", True))
    trim = bool(cfg.get("engines", {}).get("formula", {}).get("trim", True))
    out_dir.mkdir(parents=True, exist_ok=True)
    recs = []
    seq = 0
    for line_box, num, kind, text in _find_formulas(page):
        if only_numbered and not num:
            continue
        bbox = core.clamp_bbox([line_box[0] - pad, line_box[1] - pad,
                                line_box[2] + pad, line_box[3] + pad], page.rect)
        # 分式：按"分数线 + 分子/分母结构"补框；结构校验不过就保持原框（保证不劣于现状）
        stacked = False
        stack_box = None
        _bar_x = None
        if bool((cfg.get("engines", {}).get("formula", {}) or {}).get("stacked_region", True)):
            try:
                _lines = _iter_lines(page)
                # 注意：正文里也可能出现"(14)"这类引用，必须取**与当前框同一高度**的那一行
                _cand = [b for b in _lines if core.formula_number(b["text"]) == num
                         and abs(b["bbox"][1] - line_box[1]) <= 8]
                _nb = min(_cand, key=lambda b: abs(b["bbox"][0] - line_box[2])) if _cand else None
                if _nb is not None:
                    for _bar in _bar_candidates(page, _nb["bbox"], line_box):
                        _bb = _stacked_bbox(line_box, _nb["bbox"], _lines, _bar)
                        if _bb:
                            # 只登记候选框，不覆盖 bbox：基线必须以原框渲染，否则"不比现状差"无从比较
                            stack_box = core.clamp_bbox([_bb[0] - pad, _bb[1] - pad,
                                                         _bb[2] + pad, _bb[3] + pad], page.rect)
                            stacked = True
                            _bar_x = _bar
                            break
            except Exception:
                stacked = False
        pix = page.get_pixmap(dpi=dpi, clip=pymupdf.Rect(bbox))
        im2 = None
        if trim:
            from PIL import Image as _Img
            short = False
            im = _Img.frombytes("RGB", (pix.width, pix.height), pix.samples)
            scale = dpi / 72.0
            expect = (max(0, (line_box[1] - bbox[1]) * scale),
                      min(im.size[1], (line_box[3] - bbox[1]) * scale))
            im2 = _trim_to_formula_row(im, expect, keep_all=short)
            if stacked and stack_box is not None:
                # 输出级校验：分式版必须"墨迹带 2–3、墨量不减少、高度 ≤ 当前 1.8 倍"才采用，
                # 否则保留当前单行版 —— 任何情况下都不比原来差（基线用原框渲染，不能用分式框）。
                pix_s = page.get_pixmap(dpi=dpi, clip=pymupdf.Rect(*stack_box))
                im_s0 = _Img.frombytes("RGB", (pix_s.width, pix_s.height), pix_s.samples)
                # 只保留落在分数线横向范围内的墨迹带（排除"式中：…"这类解释行）
                bar_px_lo = int((_bar_x[0] - stack_box[0]) * dpi / 72.0)
                bar_px_hi = int((_bar_x[2] - stack_box[0]) * dpi / 72.0)
                im_s = _crop_math_region(im_s0, bar_px_lo, bar_px_hi)
                b_cur, ink_cur = _ink_stats(im2)
                b_new, ink_new = _ink_stats(im_s)
                if 2 <= b_new <= 3 and ink_new >= ink_cur and im_s.size[1] <= 1.8 * im2.size[1]:
                    im2 = im_s
                    bbox = stack_box
                else:
                    stacked = False
            cut, wide = _edge_ink(im2)
            if cut and wide < 0.7 and not short and not stacked:
                im3, bbox3 = _expand_for_stacked(im, page, bbox, dpi)
                if im3.size[1] > im2.size[1]:
                    im2, bbox = im3, bbox3
            if im2.size[1] < 12 or im2.size[0] < 40:
                continue
        seq += 1
        eid = core.element_id(document_id, page.number + 1, "formula", seq)
        img = out_dir / f"{eid}.png"
        if im2 is not None:
            im2.save(str(img))
        else:
            pix.save(str(img))
        prov = core.provenance(document_id, page.number + 1, "pymupdf_formula_anchor",
                               pymupdf.VersionBind, run_id, source_hash, bbox=bbox)
        rec = core.make_record(
            eid, "formula", prov,
            original_content=text, processed_content=None,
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
