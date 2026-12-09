# -*- coding: utf-8 -*-
"""表格解析引擎：三层候选（框线 / 单元格矩形网格 / 文本聚类）+ 质量分择优。

输出：每张表 = {bbox, channel, n_rows, n_cols, cells, title, number, score, caption_bbox}
单元格文本一律用 `page.get_text("text", clip=rect)` 按字符坐标取，避免词序错乱。
"""
from __future__ import annotations

import re
import statistics
from pathlib import Path

import pymupdf

import framework_core as core
from . import grid

NUM_RE = __import__("re").compile(r"^[<>≤≥±~\-—–]?\d+(?:\.\d+)?%?$")


def _trim_grid(cells: list[list[str]]) -> tuple[list[list[str]], int, int]:
    """去掉全空的尾列与首尾空行（表题/脚注常被并入网格，留下空列）。

    返回 `(grid, 首部删掉的行数, 尾部删掉的列数)`——调用方要用这两个偏移量
    去重映射 `cell_spans` 的 row/col，否则合并格会指到错误的位置。
    """
    if not cells:
        return cells, 0, 0
    grid = [list(r) for r in cells]
    ncols = max((len(r) for r in grid), default=0)
    for r in grid:
        r.extend([""] * (ncols - len(r)))
    tail = 0
    while ncols and all(not r[ncols - 1].strip() for r in grid):
        ncols -= 1
        tail += 1
    grid = [r[:ncols] for r in grid]
    lead = 0
    while grid and all(not c.strip() for c in grid[0]):
        grid.pop(0)
        lead += 1
    while grid and all(not c.strip() for c in grid[-1]):
        grid.pop()
    return grid, lead, tail


def _clean_cell(s: str) -> str:
    return __import__("re").sub(r"\s+", " ", (s or "").replace("\x00", "")).strip()


def _numeric_ratio(cells: list[list[str]]) -> float:
    vals = [c for row in cells for c in row if c]
    if not vals:
        return 0.0
    num = sum(1 for c in vals if NUM_RE.match(c.replace(" ", "")))
    return num / len(vals)


def _fill_ratio(cells: list[list[str]], spans: list[dict] | None = None) -> float:
    """填充率。被合并格覆盖的占位格算作"已填充"。

    多级表头展开后必然留下空串占位（`粒径/μm` 跨 D50/D90 → 第二个格是 ""），
    不补偿的话结构越正确分数越低，择优时反而输给结构更差的候选（DOC-006 p23 实测）。
    """
    if not cells:
        return 0.0
    covered = set()
    for s in spans or []:
        for dr in range(int(s.get("rowspan", 1) or 1)):
            for dc in range(int(s.get("colspan", 1) or 1)):
                covered.add((s.get("row", 0) + dr, s.get("col", 0) + dc))
    total = sum(len(r) for r in cells)
    filled = sum(1 for i, row in enumerate(cells) for j, c in enumerate(row)
                 if c or (i, j) in covered)
    return filled / max(1, total)


def _score(cells, bbox_area, page_area, spans=None) -> float:
    fr = _fill_ratio(cells, spans)
    nr = _numeric_ratio(cells)
    nrows = len(cells)
    ncols = max((len(r) for r in cells), default=0)
    size = min(1.0, bbox_area / max(1.0, page_area * 0.5))
    shape = 1.0 if (nrows >= 2 and ncols >= 2) else 0.3
    return round(100 * (0.4 * fr + 0.25 * nr + 0.2 * size + 0.15 * shape), 2)


def _caption_above(page, bbox, max_gap: float = 60.0):
    blocks = [b for b in (page.get_text("blocks", sort=True) or []) if len(b) >= 7 and b[6] == 0]
    best = None
    for b in blocks:
        if b[3] <= bbox[1] + 25 and (bbox[1] - b[3]) <= max_gap:
            t = (b[4] or "").strip()
            hit = core.caption_number(t)
            if hit and hit[0] == "table":
                if best is None or b[3] > best[3]:
                    best = b
    if not best:
        return None, None, ""
    t = (best[4] or "").strip()
    return [round(v, 2) for v in best[:4]], core.caption_number(t)[1], t[:200]


# ---------------------------------------------------------------- 层 1：框线表
def _cells_from_rects(page, table) -> list[list[str]] | None:
    """用行/单元格矩形重取每格文本；结构不可用时返回 None（回退 t.extract()）。"""
    rows = getattr(table, "rows", None)
    if not rows:
        return None
    out = []
    for row in rows:
        cells = getattr(row, "cells", None)
        if not cells:
            return None
        line = []
        for cell in cells:
            if cell is None:
                line.append("")
                continue
            try:
                txt = page.get_text("text", clip=pymupdf.Rect(cell), sort=True) or ""
            except Exception:
                return None
            line.append(txt.replace("\n", " "))
        out.append(line)
    return out or None


def _ruled_bounds(table) -> list[float]:
    """由 find_tables 的单元格矩形求**参考列边界**。

    必须取所有行的 x 边界并集，而不是某一行的：表头行里的组标题是**跨列合并格**
    （DOC-010 表2：c1=[88.2,146.7] 压住 D50/D90 两列，c2=None 占位），
    只看表头行会少一列；表体行的边界才是完整网格。
    """
    xs = set()
    for row in getattr(table, "rows", []) or []:
        for c in getattr(row, "cells", []) or []:
            if c is not None:
                xs.add(round(c[0], 1))
                xs.add(round(c[2], 1))
    b = sorted(xs)
    if not b:
        return []
    out = [b[0]]
    for x in b[1:]:
        if x - out[-1] >= 3.0:
            out.append(x)
    return out


def _cell_mixes_rows(page, cell) -> bool:
    """一个单元格矩形里是否**同时装着表头文字行和数据数字行**。

    find_tables 靠横线切行；表头与表体之间没有横线时（DOC-010 表3：三线表只有
    顶/底两条横线），它会把表头和第一行数据并成一个 40pt 高的大格。
    这种候选的行列数必然是错的，不能让它靠"填充率高"赢过 caption_grid。

    判据：cell 内至少 2 个视觉行，其中存在**纯数字行**（数字比 ≥0.6）**且**存在
    不含数字的行。数字比门槛不能省——DOC-006 p28 表1-11 的 `c A , 0` / `c A` 是
    公式上下标排版，含一个孤立的 `0`，数字比仅 0.25，属于正常单元格。
    """
    r = pymupdf.Rect(cell)
    words = [w for w in (page.get_text("words") or [])
             if (w[4] or "").strip()
             and r.x0 - 1 <= (w[0] + w[2]) / 2 <= r.x1 + 1
             and r.y0 - 1 <= (w[1] + w[3]) / 2 <= r.y1 + 1]
    vrows = grid.group_rows(words)
    if len(vrows) < 2:
        return False
    ratios = [grid.numeric_ratio_of_words(vr["w"]) for vr in vrows]
    return any(x >= 0.6 for x in ratios) and any(x == 0.0 for x in ratios)


def _rebuild_ruled(page, table, cells):
    """框线表的表头按"视觉行 + 参考列边界"重建，恢复 colspan/rowspan。

    只在表头行确实存在合并格（出现 None 占位）时介入——否则保持原样，
    对本来正确的框线表零影响。
    返回 `(cells, cell_spans, header_rows)`。
    """
    rows = getattr(table, "rows", None) or []
    if not rows or not any(c is None for r in rows for c in (getattr(r, "cells", None) or [])):
        return cells, [], 0
    bounds = _ruled_bounds(table)
    if len(bounds) < 3:
        return cells, [], 0
    x0, y0, x1, y1 = table.bbox
    words = [w for w in (page.get_text("words") or [])
             if (w[4] or "").strip()
             and x0 - 1 <= (w[0] + w[2]) / 2 <= x1 + 1
             and y0 - 1 <= (w[1] + w[3]) / 2 <= y1 + 1]
    vrows = grid.group_rows(words)
    if len(vrows) < 2:
        return cells, [], 0
    g, sp = grid.build_grid(vrows, bounds, drop_margin=0.0)
    # 表题常被 find_tables 并进第一行（DOC-010 表1 的 row0 就是表题），先剔除
    while g and sum(1 for c in g[0] if c and c.strip()) <= 2:
        hit = core.caption_number(" ".join(c for c in g[0] if c))
        if not hit or hit[0] != "table":
            break
        g, sp = g[1:], sp[1:]
    if len(g) < 2:
        return cells, [], 0
    body0 = None
    for i, r in enumerate(g):
        f = [c for c in r if c and c.strip()]
        if len(f) >= 2 and grid.numeric_ratio_of_cells(f) >= 0.35:
            body0 = i
            break
    if not body0:
        return cells, [], 0
    head = grid.build_header(g, sp, bounds, body0)
    if not head:
        return cells, [], 0
    hgrid, cell_spans, n_levels = head
    return hgrid + g[body0:], cell_spans, n_levels


def _candidate_ruled(page):
    out = []
    try:
        tabs = page.find_tables(strategy="lines")
    except Exception:
        return out
    for t in tabs.tables:
        # 行切分不可信（表头与首行数据被并成一格）时整表作废，交给 caption_grid
        if any(_cell_mixes_rows(page, c)
               for r in (getattr(t, "rows", None) or [])
               for c in (getattr(r, "cells", None) or []) if c is not None):
            continue
        # 逐"单元格矩形"重取文本并按坐标排序，而不是用 t.extract()：
        # find_tables 的内置抽取会把同一格内的 "98.5" 拼成 "98 5 / ."（DOC-105 表1 已复现），
        # 属于数值级损坏；按 clip+sort 重取可得到 "≥98.5" / "≤0.025" / "50-80"。
        cells = _cells_from_rects(page, t)
        if cells is None:
            try:
                data = t.extract()
            except Exception:
                continue
            if not data:
                continue
            cells = [[_clean_cell(c) for c in row] for row in data]
        else:
            cells = [[_clean_cell(c) for c in row] for row in cells]
        if not cells:
            continue
        if len(cells) < 2 or max(len(r) for r in cells) < 2:
            continue
        cells, cell_spans, header_rows = _rebuild_ruled(page, t, cells)
        bbox = [round(v, 2) for v in t.bbox]
        out.append({"cells": cells, "bbox": bbox, "channel": "ruled",
                    "cell_spans": cell_spans, "header_rows": header_rows})
    return out


# ---------------------------------------------------------------- 层 2：单元格矩形网格
def _candidate_cell_grid(page, cfg):
    rects = []
    for d in page.get_drawings():
        r = d.get("rect")
        if r is None:
            continue
        # 只收“单元格大小”的矩形：过宽/过高多为页面分隔线或图框
        if 12 <= r.width <= page.rect.width * 0.55 and 8 <= r.height <= page.rect.height * 0.25 \
                and r.width * r.height <= page.rect.width * page.rect.height * 0.25:
            rects.append((r.x0, r.y0, r.x1, r.y1))
    if len(rects) < 6:
        return []
    xs = sorted({round(r[0], 1) for r in rects} | {round(r[2], 1) for r in rects})
    ys = sorted({round(r[1], 1) for r in rects} | {round(r[3], 1) for r in rects})
    if not (3 <= len(xs) <= 20 and 3 <= len(ys) <= 40):
        return []
    out = []
    # 以矩形簇的并集为表区；仅保留覆盖 >=60% 宽度的行带
    cluster = [min(r[0] for r in rects), min(r[1] for r in rects),
               max(r[2] for r in rects), max(r[3] for r in rects)]
    rows, spans = [], []
    for i in range(len(ys) - 1):
        y0, y1 = ys[i], ys[i + 1]
        if y1 - y0 < 4:
            continue
        row = []
        for j in range(len(xs) - 1):
            x0, x1 = xs[j], xs[j + 1]
            if x1 - x0 < 4:
                row.append("")
                continue
            txt = page.get_text("text", clip=pymupdf.Rect(x0, y0, x1, y1), sort=True) or ""
            row.append(_clean_cell(txt))
        if sum(1 for c in row if c) >= 2:      # 至少两格有字才算表格行
            rows.append(row); spans.append((y0, y1))
    if len(rows) < 2 or max((len(r) for r in rows), default=0) < 2:
        return out
    cells = [[_clean_cell(c) for c in r] for r in rows]
    if _fill_ratio(cells) < 0.5 or _numeric_ratio(cells) < 0.2:
        return out
    bbox = [min(r[0] for r in rects), spans[0][0], max(r[2] for r in rects), spans[-1][1]]
    area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])
    if area > page.rect.width * page.rect.height * 0.6:
        return out
    out.append({"cells": cells, "bbox": [round(v, 2) for v in bbox], "channel": "cell_grid"})
    return out


# ---------------------------------------------------------------- 层 3：文本聚类
def _candidate_text_cluster(page, cfg):
    """全页文本聚类：找"行内多词 + 行距紧凑"的连续块，再用同一套竖向投影切列。

    列切分改用 `grid.project`（跨行一致性走廊），替代旧的"按词 x0 间隙 >6pt 聚类"——
    后者在表头分行排版时会把同一列拆成两列、把两列并成一列。
    """
    words = page.get_text("words") or []
    if len(words) < 12:
        return []
    blocks = _split_runs(grid.group_rows(words), min_rows=3)
    bands = _page_bands(page)
    out = []
    for blk in blocks:
        if sum(1 for r in blk if len(r["w"]) >= 2) < 3:
            continue
        bw = [w for r in blk for w in r["w"]]
        for bx0, bx1 in bands:
            sub = [w for w in bw if bx0 <= (w[0] + w[2]) / 2 <= bx1]
            if len(sub) < 9:
                continue
            proj = grid.project(sub)
            if not proj or not proj["bbox"]:
                continue
            cells = [[_clean_cell(c) for c in row] for row in proj["cells"]]
            ncols = len(cells[0])
            if ncols < 2 or ncols > 12:
                continue
            flat = [c for row in cells for c in row if c]
            if not flat:
                continue
            mean_len = sum(len(c) for c in flat) / len(flat)
            if mean_len > 14 or max(len(c) for c in flat) > 60:
                continue
            if _numeric_ratio(cells) < 0.15:
                continue
            out.append({"cells": cells, "cells_raw": proj["cells_raw"], "bbox": proj["bbox"],
                        "channel": "text_cluster", "header_rows": proj["header_rows"],
                        "cell_spans": proj.get("cell_spans") or []})
    return out


def _page_bands(page):
    """把页面按页级栏缝切成若干横向带（单栏页只有一条）。"""
    words = [w for w in (page.get_text("words") or []) if (w[4] or "").strip()]
    if not words:
        return [(0.0, page.rect.width)]
    x_lo = min(w[0] for w in words)
    x_hi = max(w[2] for w in words)
    bounds = [x_lo] + [0.5 * (a + b) for a, b in grid.page_corridors(page)] + [x_hi]
    return [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)
            if bounds[i + 1] - bounds[i] >= 25]


def _split_runs(rows, min_rows: int = 3):
    """把行按纵向间距切成若干"表块"（相邻表之间通常隔着一段正文或大行距）。"""
    runs, cur = [], []
    for r in rows:
        if not cur:
            cur = [r]
            continue
        gap = r["cy"] - cur[-1]["cy"]
        if gap <= max(8.0, 2.2 * max(r["h"], cur[-1]["h"])):
            cur.append(r)
        else:
            if len(cur) >= min_rows:
                runs.append(cur)
            cur = [r]
    if len(cur) >= min_rows:
        runs.append(cur)
    return runs


def _caption_bottom(page, cap) -> float:
    """表题折行时把续行并入题注，返回题注的**实际下边界**。

    外文期刊的表题常折成 2–3 行（DOC-013：`...special MgO` / `products made by
    different corporations`），若只取首行下边界，续行会被当成表头并进第一列。
    判据：字号与题注一致（±0.6pt）、紧跟其下（≤1.6 倍行高）、不含数字、与题注横向重叠。
    表头字号通常小于题注（DOC-013 题注 8.2pt / 表头 6.8pt），据此分开。
    """
    bottom = cap[3]
    try:
        d = page.get_text("dict")
    except Exception:
        return bottom
    lines = []
    for b in d.get("blocks", []):
        if b.get("type") != 0:
            continue
        for l in b.get("lines", []):
            spans = l.get("spans") or []
            if not spans:
                continue
            txt = "".join(s.get("text", "") for s in spans)
            sz = max((s.get("size", 0.0) for s in spans), default=0.0)
            lines.append((l["bbox"], sz, txt))
    cap_sz = max([sz for bb, sz, _ in lines
                  if bb[1] < cap[3] and bb[3] > cap[1]
                  and bb[0] < cap[2] and bb[2] > cap[0]] or [0.0])
    if cap_sz <= 0:
        return bottom
    cap_h = max(1.0, cap[3] - cap[1])
    for _ in range(2):
        nxt = None
        for bb, sz, txt in lines:
            if bb[1] < bottom - 0.5:
                continue
            if bb[1] - bottom > 1.6 * cap_h:
                continue
            if abs(sz - cap_sz) > 0.6:
                continue
            if re.search(r"\d", txt or ""):
                continue
            if bb[2] < cap[0] or bb[0] > cap[2]:
                continue
            if nxt is None or bb[1] < nxt[0][1]:
                nxt = (bb, sz, txt)
        if not nxt:
            break
        bottom = nxt[0][3]
    return bottom


def _block_font_size(page, block) -> float:
    """文本块的主字号（取块内各 span 的最大字号）。"""
    try:
        d = page.get_text("dict")
    except Exception:
        return 0.0
    sizes = []
    for b in d.get("blocks", []):
        if b.get("type") != 0:
            continue
        bb = b.get("bbox") or [0, 0, 0, 0]
        if bb[0] > block[2] or bb[2] < block[0] or bb[1] > block[3] or bb[3] < block[1]:
            continue
        for l in b.get("lines", []):
            for s in l.get("spans", []) or []:
                if (s.get("text") or "").strip():
                    sizes.append(float(s.get("size", 0.0)))
    return max(sizes) if sizes else 0.0


def _caption_anchors(page, blocks) -> list:
    """挑出真正独立的表题块，剔除**表题续行**。

    中英对照表题是两块（DOC-006 p23：`表1.6 工业轻烧氧化镁主要技术指标` +
    `Table1.6 Main technical indexes of ...`）。若把续行也当锚点，窗口会从
    续行**下方**开始，正好把表头整段漏掉（实测只框到 6 行数据）。

    判据：紧跟在上一条表题下方（≤1.6 倍行高）、横向重叠、**且字号一致（±0.6pt）**。
    字号这条不能省——DOC-006 p54 正文里有一句"表4.4 为按照正交设计表…"引用，
    字号比真表题大 2pt，不加字号就会被误当续行，反而把真表题剔掉。
    """
    caps = [b for b in blocks
            if (core.caption_number((b[4] or "").strip()) or ("", ""))[0] == "table"]
    anchors: list = []
    for c in sorted(caps, key=lambda b: b[1]):
        if anchors:
            prev = anchors[-1]
            h = max(prev[3] - prev[1], c[3] - c[1], 1.0)
            if 0 < c[1] - prev[3] <= 1.6 * h and c[0] < prev[2] and c[2] > prev[0]:
                s_prev, s_cur = _block_font_size(page, prev), _block_font_size(page, c)
                if s_prev > 0 and s_cur > 0 and abs(s_prev - s_cur) <= 0.6:
                    continue
        anchors.append(c)
    return anchors


def _candidate_caption_grid(page, cfg, win: float = 320.0):
    """表题锚定的网格重建（通道 caption_grid）。

    针对"扫描件 + 无框线 + OCR 文字层"的表格：层 1（框线）无框可依，
    层 2（单元格矩形）无矩形，层 3（文本聚类）会被密集数字列打碎（DOC-101 TABLE I 实测 0 候选）。
    本层只在**表题下方**的窗口内工作，因此误检面很窄。

    列切分交给 `grid.project`（全局竖向投影），不再逐行按空隙切格——
    逐行切会让"分行排版"的表头错位（DOC-010 表1 表头整行左移一列、MgO/CaO 两列被压成一列）。
    """
    out = []
    blocks = [b for b in (page.get_text("blocks", sort=True) or []) if len(b) >= 7 and b[6] == 0]
    caps = _caption_anchors(page, blocks)
    if not caps:
        return out
    words_all = page.get_text("words") or []
    for cap in caps:
        bottom = _caption_bottom(page, cap)
        # 窗口下界不得越过下一条表题，否则同一页两张表会被并成一张
        nxt = [b[1] for b in caps if b[1] > bottom + 2]
        y_hi = bottom + win
        if nxt:
            y_hi = min(y_hi, min(nxt) - 2)
        # 横向收敛到题注所在栏：否则邻栏正文的词会并进表体（DOC-010 表1/表3 实测）
        bx0, bx1 = grid.band_for_caption(page, cap[0], cap[2])
        words = [w for w in words_all
                 if bottom - 1 <= (w[1] + w[3]) / 2 <= y_hi
                 and bx0 - 2 <= (w[0] + w[2]) / 2 <= bx1 + 2
                 and (w[4] or "").strip()]
        if len(words) < 9:
            continue
        for run in _split_runs(grid.group_rows(words)):
            rw = [w for r in run for w in r["w"]]
            proj = grid.project(rw)
            if not proj or not proj["bbox"]:
                continue
            cells = proj["cells"]
            if len(cells[0]) < 3 or len(cells) < 3:
                continue
            flat = [c for row in cells for c in row if c]
            if not flat:
                continue
            mean_len = sum(len(c) for c in flat) / len(flat)
            # 用"平均单元格长度 + 数字格占比"识别正文：OCR 表格里会有个别长格（合并格/脚注），
            # 不能因为单个长格就放弃整段（TABLE I 首版即被 57 字符的格误杀）。
            if mean_len > 20:
                break                      # 已经进入正文段落，停止（表格在上、正文在下）
            if grid.numeric_ratio_of_cells(flat) < 0.25:
                continue
            out.append({"cells": cells, "cells_raw": proj["cells_raw"],
                        "bbox": proj["bbox"], "channel": "caption_grid",
                        "header_rows": proj["header_rows"],
                        "cell_spans": proj.get("cell_spans") or []})
            break
    return out


# ---------------------------------------------------------------- 主入口
def parse_page(page, cfg: dict, document_id: str, run_id: str, source_hash: str) -> list[dict]:
    page_area = page.rect.width * page.rect.height
    cands = []
    cands += _candidate_ruled(page)
    if cfg.get("engines", {}).get("table", {}).get("enable_cell_grid", True):
        cands += _candidate_cell_grid(page, cfg)
    if cfg.get("engines", {}).get("table", {}).get("enable_text_cluster", True):
        cands += _candidate_text_cluster(page, cfg)
    if cfg.get("engines", {}).get("table", {}).get("enable_caption_grid", True):
        cands += _candidate_caption_grid(page, cfg)

    # 过滤：无表题的候选必须"数字密集且单元格短"，否则视为正文（双栏正文常被误判）
    filtered = []
    for c in cands:
        cap_bbox, cap_num, cap_txt = c.get("cap") or _caption_above(page, c["bbox"])
        flat = [x for row in c["cells"] for x in row if x]
        mean_len = (sum(len(x) for x in flat) / len(flat)) if flat else 99
        dense = _numeric_ratio(c["cells"]) >= 0.35 and mean_len <= 10
        if not cap_txt:
            # 无表题的极小网格多为坐标轴刻度（DOC-101 p3 的 "028 030 035" 2×3 网格）
            if not dense or len(c["cells"]) < 3 or len(c["cells"][0]) < 2 or len(flat) < 8:
                continue
        if cap_txt:
            c["cap"] = (cap_bbox, cap_num, cap_txt)
        filtered.append(c)

    # 去重：IoU>0.35 或 一个框包含另一个 >70% 面积，留分高者
    scored = []
    for c in filtered:
        area = max(1.0, (c["bbox"][2] - c["bbox"][0]) * (c["bbox"][3] - c["bbox"][1]))
        c["score"] = min(100.0, _score(c["cells"], area, page_area, c.get("cell_spans")) + (8.0 if c.get("cap") else 0.0))
        scored.append(c)
    scored.sort(key=lambda x: -x["score"])

    def _same(a, b):
        if core.bbox_iou(a, b) > 0.35:
            return True
        ia = (a[2] - a[0]) * (a[3] - a[1])
        ib = (b[2] - b[0]) * (b[3] - b[1])
        inter = core.bbox_iou(a, b) * (ia + ib) / max(1e-6, 1 + core.bbox_iou(a, b))
        return (inter / max(1e-6, min(ia, ib))) > 0.7

    kept = []
    for c in scored:
        if any(_same(c["bbox"], k["bbox"]) for k in kept):
            continue
        kept.append(c)

    # 统一清掉全空行/列（表题续行、脚注列常留下空位，会让 n_cols 虚高）
    for c in kept:
        c["cells"], lead, tail = _trim_grid(c["cells"])
        spans = c.get("cell_spans") or []
        if spans:
            ncols_now = len(c["cells"][0]) if c["cells"] else 0
            c["cell_spans"] = [
                {**s, "row": s["row"] - lead, "col": s["col"]}
                for s in spans
                if 0 <= s["row"] - lead < len(c["cells"]) and s["col"] < ncols_now
            ]
        else:
            c["cell_spans"] = []

    min_score = float(cfg.get("engines", {}).get("table", {}).get("min_score", 35))
    recs = []
    for i, c in enumerate(kept, 1):
        if c["score"] < min_score:
            continue
        cap_bbox, cap_num, cap_txt = c.get("cap") or _caption_above(page, c["bbox"])
        ncols = max(len(r) for r in c["cells"])
        cells = [r + [""] * (ncols - len(r)) for r in c["cells"]]
        prov = core.provenance(document_id, page.number + 1, "pymupdf_table",
                               pymupdf.VersionBind, run_id, source_hash, bbox=c["bbox"])
        rec = core.make_record(
            core.element_id(document_id, page.number + 1, "table", i), "table", prov,
            original_content=cells, processed_content=cells,
            quality_status="B" if c["score"] >= 60 else "C",
            review_status="pending",
            n_rows=len(cells), n_cols=ncols, cells=cells,
            channel=c["channel"], score=c["score"],
            table_title=cap_txt or None, table_number=cap_num,
            caption_bbox=cap_bbox,
            header_rows=c.get("header_rows") or 0,
            cells_raw=c.get("cells_raw"),
            cell_spans=c.get("cell_spans") or [],
            continuation=bool(cap_txt and cap_txt.startswith("续")) or bool(cap_num and str(cap_num).startswith("续")),
            confidence_extraction=round(min(1.0, c["score"] / 100), 3),
        )
        recs.append(rec)
    return recs


def parse_document(pdf_path: str | Path, cfg: dict, ctx: core.RunContext,
                   pages: list[int] | None = None,
                   document_id: str | None = None) -> list[dict]:
    p = Path(pdf_path)
    document_id = document_id or core.doc_id(p.stem.replace("文献", ""))
    src_hash = core.sha256_file(p)
    doc = pymupdf.open(str(p))
    out = []
    try:
        for page in doc:
            if pages and (page.number + 1) not in pages:
                continue
            out += parse_page(page, cfg, document_id, ctx.run_id, src_hash)
    finally:
        doc.close()
    return out
