# -*- coding: utf-8 -*-
"""无框线表格的列切分（竖向投影 / whitespace corridor）。

问题背景
--------
旧实现（`_rows_to_cells`）逐行按"词间空隙 > 5pt"切格，两个硬伤：

1. **表头行被切碎**：表头是"逐行排版"的（`初始颗` / `粒形貌` 在相邻两行），每行
   单独按空隙切，列数就与表体不一致，于是整行左移一列（DOC-010 表1/表2、DOC-013
   表1/表2 均复现）。
2. **列距小于阈值时并列**：`MgO 含量`（184.3–217.0）与 `CaO 含量`（219.4–250.0）
   之间只有 2.4pt，5 列被压成 4 列。

本模块改用**全局竖向投影**：一列边界必须在多数行里"都是空隙"（whitespace
corridor），且很少被墨迹覆盖。这样表头行与表体行共用同一套边界，表头自然对齐；
边界由跨行一致性决定，2.4pt 的窄缝也能切出来。

为避免"表头比表体宽"导致的漏切（DOC-004「矿粉」与「焙烧温度/℃」之间被
「焙烧温度/」的墨迹盖住），先只用**数字行**定列，再把所有词投影到该网格。

术语
----
- 行 `row`：同一基线上的词（`{"cy", "h", "w": [word,...]}`）
- 走廊 `corridor`：x 区间内没有任何词跨过（本行内为词间空隙）
- 支撑 `inner[x]`：有多少行在 x 处"是词间空隙"
"""
from __future__ import annotations

import math
import re

STEP = 0.5                      # 投影采样步长（pt）
NUM_RE = re.compile(r"^[<>≤≥±~\-—–＜＞]?\s*\d+(?:[.．]\s?\d+)?%?$")
CJK_RE = re.compile(r"[\u3400-\u9fff\uff00-\uffef]")


def join_cells(prev: str, add: str) -> str:
    """拼接同一格内的多段文字：两侧都是中文时不加空格（"样品"+"编号"→"样品编号"）。"""
    prev, add = (prev or "").strip(), (add or "").strip()
    if not prev:
        return add
    if not add:
        return prev
    if CJK_RE.match(prev[-1]) and CJK_RE.match(add[0]):
        return prev + add
    return prev + " " + add


# ------------------------------------------------------------------ 行分组
def group_rows(words, tol: float = 0.5):
    """把词按纵向重心聚成行；同一行的词按 x 排序。"""
    ws = sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    rows: list[dict] = []
    for w in ws:
        cy = (w[1] + w[3]) / 2
        h = w[3] - w[1]
        tgt = None
        for r in rows:
            if abs(cy - r["cy"]) <= tol * max(h, r["h"], 1.0):
                tgt = r
                break
        if tgt is None:
            rows.append({"cy": cy, "h": h, "w": [w]})
        else:
            tgt["w"].append(w)
            tgt["cy"] = sum((x[1] + x[3]) / 2 for x in tgt["w"]) / len(tgt["w"])
            tgt["h"] = sum(x[3] - x[1] for x in tgt["w"]) / len(tgt["w"])
    rows.sort(key=lambda r: r["cy"])
    for r in rows:
        r["w"].sort(key=lambda w: w[0])
    return rows


def numeric_ratio_of_words(words) -> float:
    vals = [w[4].replace(" ", "") for w in words]
    if not vals:
        return 0.0
    return sum(1 for v in vals if NUM_RE.match(v)) / len(vals)


def numeric_ratio_of_cells(cells) -> float:
    vals = [c.replace(" ", "") for c in cells if c and c.strip()]
    if not vals:
        return 0.0
    return sum(1 for v in vals if NUM_RE.match(v)) / len(vals)


# ------------------------------------------------------------------ 列边界
def column_bounds(rows, lo: float | None = None, hi: float | None = None,
                  min_cut_w: float = 3.0, merge_w: float = 8.0,
                  min_col_w: float = 6.0, support: float = 0.5,
                  cover_tol: float = 0.35, verbose: bool = False) -> list[float]:
    """由行的词投影求列边界。返回 [x0, c1, c2, ..., xn]；失败返回 []。

    min_cut_w  走廊宽度下限：OCR 会在 "98. 12" 这类数字中间留 0.5–2pt 的假缝，
               实测真列缝 ≥5.5pt，取 3pt 可滤掉假缝（DOC-013 实测）。
    merge_w   切点合并距离：同一列缝被个别行"打断"成两条走廊时留宽的那条。
    support   支撑比例：至少多少比例的"多词行"在该处有空隙。
    cover_tol 墨迹容忍：允许多少比例的行的词跨过该处（表头比表体宽的情形）。
    """
    if len(rows) < 2:
        return []
    allw = [w for r in rows for w in r["w"]]
    if not allw:
        return []
    lo = min(w[0] for w in allw) if lo is None else lo
    hi = max(w[2] for w in allw) if hi is None else hi
    if hi - lo < 8:
        return []
    n = int((hi - lo) / STEP) + 2
    cover = [0] * n
    inner = [0] * n
    for r in rows:
        ws = r["w"]
        for w in ws:
            for i in range(max(0, int((w[0] - lo) / STEP)),
                           min(n - 1, int((w[2] - lo) / STEP)) + 1):
                cover[i] += 1
        for i in range(len(ws) - 1):
            g0, g1 = ws[i][2], ws[i + 1][0]
            if g1 - g0 <= 0.8:
                continue
            for j in range(max(0, int((g0 - lo) / STEP) + 1),
                           min(n - 1, int((g1 - lo) / STEP))):
                inner[j] += 1
    elig = max(1, sum(1 for r in rows if len(r["w"]) >= 3))
    need = max(2, int(math.ceil(support * elig)))
    maxcov = cover_tol * len(rows)
    ok = [inner[i] >= need and cover[i] <= maxcov for i in range(n)]

    raw, i = [], 0
    while i < n:
        if ok[i]:
            j = i
            while j + 1 < n and ok[j + 1]:
                j += 1
            x0, x1 = lo + i * STEP, lo + j * STEP
            if x1 - x0 >= min_cut_w:
                raw.append({"mid": 0.5 * (x0 + x1), "w": x1 - x0})
            i = j + 1
        else:
            i += 1

    merged: list[dict] = []
    for c in raw:
        if merged and c["mid"] - merged[-1]["mid"] < merge_w:
            if c["w"] > merged[-1]["w"]:
                merged[-1] = c
        else:
            merged.append(c)

    bounds = [lo] + [c["mid"] for c in merged] + [hi]
    out = [bounds[0]]
    for b in bounds[1:]:
        if b - out[-1] >= min_col_w:
            out.append(b)
    if verbose:
        print("    elig=%d need=%d raw=%s" %
              (elig, need, [(round(c["mid"], 1), round(c["w"], 1)) for c in raw]))
    return out if len(out) >= 2 else []


# ------------------------------------------------------------------ 网格
def page_corridors(page, min_w: float = 10.0, tol_ratio: float = 0.10) -> list[tuple]:
    """整页级"竖向走廊"（栏缝）。

    只用于**区分栏缝与表内列距**：表内相邻两列之间的空隙（DOC-010 表2 的宽仅 15pt）
    在本页的正文段落处会被填满，而真正的栏缝在绝大多数页行上都是空的。
    因此判据取"跨越该 x 的页行比例 ≤ tol_ratio"，允许标题/通栏图注等少数几行穿过。
    """
    words = [w for w in (page.get_text("words") or []) if (w[4] or "").strip()]
    if len(words) < 20:
        return []
    rows = group_rows(words)
    x_lo = min(w[0] for w in words)
    x_hi = max(w[2] for w in words)
    n = max(2, int(x_hi - x_lo) + 1)
    cross = [0] * n
    for r in rows:
        for w in r["w"]:
            for i in range(max(0, int(w[0] - x_lo)), min(n - 1, int(w[2] - x_lo)) + 1):
                cross[i] += 1
    thr = max(1, int(math.ceil(tol_ratio * len(rows))))
    out, cur, bs = [], 0, 0
    for i in range(n):
        if cross[i] <= thr:
            if cur == 0:
                bs = i
            cur += 1
        else:
            if cur >= min_w:
                out.append((x_lo + bs, x_lo + i))
            cur = 0
    if cur >= min_w:
        out.append((x_lo + bs, x_lo + n))
    return out


def band_for_caption(page, cap_x0: float, cap_x1: float) -> tuple[float, float]:
    """题注所在栏的横向范围：从题注向左右扩展到最近的页级栏缝。

    表格可能比题注宽（题注居中排版），所以只用**页级走廊**截断，
    表内列距不会被误当成栏缝（否则会把"样品编号"列切掉——DOC-010 表2 踩过）。
    """
    words = [w for w in (page.get_text("words") or []) if (w[4] or "").strip()]
    if not words:
        return 0.0, page.rect.width
    x_lo = min(w[0] for w in words)
    x_hi = max(w[2] for w in words)
    left, right = x_lo, x_hi
    for a, b in page_corridors(page):
        if b <= cap_x0 + 1:
            left = max(left, b)
        elif a >= cap_x1 - 1:
            right = min(right, a)
            break
    if right - left < 25:
        return x_lo, x_hi
    return left, right


def build_grid(rows, bounds, drop_margin: float = 0.0):
    """把每个词按中心 x 放进列；中心落在 [lo-m, hi+m] 之外的词丢弃。

    同时返回 `spans`：每个单元格里所有词的实际 x 范围 (x0, x1)。
    它是 colspan 还原的唯一依据——"这个表头文字到底覆盖了哪几列"只能靠几何判断，
    不能靠"它被归到了哪一列"（`粒径/μm` 中心落在 D90 列，却同时覆盖 D50 与 D90）。
    """
    lo, hi = bounds[0] - drop_margin, bounds[-1] + drop_margin
    ncols = len(bounds) - 1
    grid, spans = [], []
    for r in rows:
        cells = [""] * ncols
        sp = [None] * ncols
        for w in r["w"]:
            cx = (w[0] + w[2]) / 2
            if cx < lo or cx > hi:
                continue
            j = ncols - 1
            for k in range(ncols):
                if bounds[k] <= cx < bounds[k + 1]:
                    j = k
                    break
            cells[j] = join_cells(cells[j], w[4])
            cur = sp[j]
            sp[j] = (min(cur[0], w[0]), max(cur[1], w[2])) if cur else (w[0], w[2])
        grid.append(cells)
        spans.append(sp)
    return grid, spans


def _filled(row):
    return [c for c in row if c and c.strip()]


def prune_edges(grid, spans, n_cols):
    """剔除边缘的"散文行"（叙述段落）与"散文列"（邻栏长句）。

    表区上下常紧贴正文段落、左右常紧邻另一栏。只按"格数少"剔除会误杀**表头行**
    ——表头本身就是分行的，一行只有一两格（`初始颗` / `粒形貌`）。所以改用：
      上缘：只删"整行 0 格"或"1 格且 ≥20 字"（表题续行/段落残句）；
      下缘：以"最后一个含数字的行"为表尾（数字格数 ≥ 表体峰值的一半），
            之后的小节标题（`2.4 纯度分析`）与正文段落一并切掉。

    `spans` 与 `grid` 同步裁剪——表头 colspan 还原要靠 spans 的真实 x 范围，
    一旦错位就会把组标题判成单列。
    """
    if not grid:
        return grid, spans, 0, 0, 0

    def sparse_prose(row):
        f = _filled(row)
        return len(f) == 0 or (len(f) == 1 and len(f[0]) >= 20)

    a, b = 0, len(grid) - 1
    while a < b and sparse_prose(grid[a]):
        a += 1
    numcnt = [sum(1 for c in _filled(r) if NUM_RE.match(c.replace(" ", ""))) for r in grid]
    peak = max(numcnt) if numcnt else 0
    if peak >= 1:
        need = max(1, int(math.ceil(0.5 * peak)))
        last = max([i for i in range(a, len(grid)) if numcnt[i] >= need], default=b)
        b = last
    else:
        while b > a and sparse_prose(grid[b]):
            b -= 1
    grid = [list(r) for r in grid[a:b + 1]]
    spans = [list(s) for s in spans[a:b + 1]]
    top_trim = a

    def prose(j):
        vals = [r[j] for r in grid if r[j] and r[j].strip()]
        if not vals:
            return True
        mean = sum(len(v) for v in vals) / len(vals)
        return mean >= 22 or max(len(v) for v in vals) >= 45

    l, rr = 0, n_cols - 1
    while l < rr and prose(l):
        l += 1
    while rr > l and prose(rr):
        rr -= 1
    return ([r[l:rr + 1] for r in grid], [s[l:rr + 1] for s in spans],
            top_trim, l, n_cols - 1 - rr)


def merge_header(grid):
    """表体之前的连续表头行按列纵向合并；返回 (grid, header_rows)。

    表头是按"视觉行"排版的（`初始颗` / `粒形貌`），逐行输出会让下游误读成两条数据。
    这里只在**第一行数字行之前**合并，列内容按从上到下顺序拼接并去重。

    这是**没有组标题**时的兜底路径；有组标题时走 `build_header`。
    """
    body0 = None
    for i, r in enumerate(grid):
        f = _filled(r)
        if len(f) >= 2 and numeric_ratio_of_cells(f) >= 0.35:
            body0 = i
            break
    if not body0:                      # body0 为 None 或 0：没有表头可并
        return grid, 0
    head = [[""] * len(grid[0])]
    for r in grid[:body0]:
        for j, c in enumerate(r):
            c = (c or "").strip()
            if c and c not in head[0][j]:
                head[0][j] = join_cells(head[0][j], c)
    return head + grid[body0:], body0


# ------------------------------------------------------------------ 表头 colspan
def _covered_cols(x0: float, x1: float, bounds, min_abs: float = 4.0,
                  min_ratio: float = 0.15) -> list[int]:
    """一段文字实际覆盖了哪几列。

    判据是**几何重叠**而不是"中心落在哪一列"：组标题 `粒径/μm`（103.7–130.6）
    中心落在 D90 列，但它同时压住 D50 列 12.4pt、D90 列 14.5pt，所以它跨两列。
    阈值取"绝对 ≥4pt 且 ≥列宽的 15%"——低于此的擦边（`编号` 压住邻列 0.9pt）不算。
    """
    cols = []
    for k in range(len(bounds) - 1):
        a, b = bounds[k], bounds[k + 1]
        ov = min(x1, b) - max(x0, a)
        if ov >= max(min_abs, min_ratio * (b - a)):
            cols.append(k)
    return cols


def _header_labels(cells, spans, gap_tol: float = 1.0) -> list[dict]:
    """把一个视觉行的单元格并成"标签段"。

    组标题有时被 OCR/排版拆成多个词，分落在相邻两列（如 `粒径` / `/μm`）。
    只按"相邻且间隙极小"合并，阈值必须**远小于最小列缝**：DOC-010 表1 的
    `MgO 含量`（184.3–217.0）与 `CaO 含量`（219.4–250.0）之间只有 2.4pt 的真列缝，
    阈值放到 2.5pt 就会把两个独立列头误并成一个组标题。
    """
    labels: list[dict] = []
    for j, (txt, sp) in enumerate(zip(cells, spans)):
        if not txt or not txt.strip() or sp is None:
            continue
        if labels and labels[-1]["j1"] == j - 1 and sp[0] - labels[-1]["x1"] <= gap_tol:
            L = labels[-1]
            L["text"] = join_cells(L["text"], txt.strip())
            L["x1"] = max(L["x1"], sp[1])
            L["j1"] = j
        else:
            labels.append({"j0": j, "j1": j, "text": txt.strip(),
                           "x0": sp[0], "x1": sp[1]})
    return labels


GROUP_MAX_LEN = 12
CAPTION_LIKE_RE = re.compile(r"(表|图|Table|Fig\.?|Figure)\s*\.?\s*\d", re.I)


def _is_group_title(text: str) -> bool:
    """这段跨列文字真的是"组标题"吗？

    组标题短（`粒径/μm` / `磁性能` / `化学成分`），且不会带图表编号。
    这条约束用来挡**表题残句**——DOC-006 p23 的中英表题续行被并进表头区后，
    `Table1.6 Main MgO≥`、`工业轻烧氧化镁主要技术指标` 同样会跨列，
    不挡就会把整张表的表头重建成三层，比原来的单行合并更糟。
    """
    t = (text or "").strip()
    if not t or len(t) > GROUP_MAX_LEN:
        return False
    return not CAPTION_LIKE_RE.search(t)


def build_header(grid, spans, bounds, body0: int):
    """还原表头的多级结构（组标题 colspan + 纵向合并 rowspan）。

    返回 `(header_grid, cell_spans, n_levels)`；**无组标题时返回 None**，
    调用方退回 `merge_header` 的单行合并——这样其余表格的行为一字不变。

    做法
    ----
    1. 每个表头视觉行先并成"标签段"，再用几何重叠求它覆盖的列区间 [c0, c1]。
    2. 覆盖多列的标签是**父标题**；它下方的标签层级 = 父层级 + 1。
       同层同列的多个标签按行序拼成一个（`样品` + `编号` → `样品编号`，
       `铁损P17/50` + `W/kg` → `铁损P17/50 W/kg`）。
    3. 输出用**空串占位**展开（与 MinerU 通道一致），同时给出 `cell_spans`
       记录每个合并格的真实 row/col/rowspan/colspan，供下游还原 HTML/LaTeX。
    """
    if body0 <= 0:
        return None
    ncols = len(bounds) - 1
    labs: list[dict] = []
    for i in range(body0):
        for L in _header_labels(grid[i], spans[i]):
            cols = _covered_cols(L["x0"], L["x1"], bounds)
            if not cols:
                cols = [min(max(L["j0"], 0), ncols - 1)]
            L["c0"], L["c1"], L["row"] = cols[0], cols[-1], i
            labs.append(L)
    if not labs:
        return None
    # 跨列但不是组标题（表题残句/长句）的标签降级成普通单列标签，不参与分层
    if not any(L["c1"] > L["c0"] and _is_group_title(L["text"]) for L in labs):
        return None
    for L in labs:
        if L["c1"] > L["c0"] and not _is_group_title(L["text"]):
            L["c1"] = L["c0"]
    labs.sort(key=lambda L: (L["row"], L["c0"]))

    placed: list[tuple] = []            # (level, c0, c1)
    for L in labs:
        lv = 0
        for P in labs:
            if P is L or "level" not in P or P["row"] >= L["row"]:
                continue
            if P["c1"] > P["c0"] and not (P["c1"] < L["c0"] or P["c0"] > L["c1"]):
                lv = max(lv, P["level"] + 1)
        # 同层"部分重叠"（如 c1-c2 与 c2-c3）才下沉；列区间完全相同的不算冲突，
        # 那是同一格折行（`样品` / `编号`），必须合并而不是拆成两层。
        while any(pl == lv and not (pc1 <= L["c0"] or pc0 >= L["c1"])
                  and (pc0, pc1) != (L["c0"], L["c1"])
                  for pl, pc0, pc1 in placed):
            lv += 1
        L["level"] = lv
        placed.append((lv, L["c0"], L["c1"]))

    n_levels = max(L["level"] for L in labs) + 1
    if n_levels < 2:
        return None                    # 没有真正的组标题 → 走旧逻辑

    merged: dict[tuple, dict] = {}
    for L in labs:
        key = (L["level"], L["c0"], L["c1"])
        if key not in merged:
            merged[key] = {"level": L["level"], "c0": L["c0"], "c1": L["c1"], "text": ""}
        m = merged[key]
        if L["text"] and L["text"] not in m["text"]:
            m["text"] = join_cells(m["text"], L["text"])
    ms = sorted(merged.values(), key=lambda m: (m["level"], m["c0"]))

    head = [["" for _ in range(ncols)] for _ in range(n_levels)]
    cell_spans = []
    for m in ms:
        lv, c0, c1 = m["level"], m["c0"], m["c1"]
        head[lv][c0] = m["text"]
        rs = 1
        while lv + rs < n_levels and not any(
                o["level"] == lv + rs and not (o["c1"] < c0 or o["c0"] > c1) for o in ms):
            rs += 1
        cell_spans.append({"row": lv, "col": c0, "colspan": c1 - c0 + 1,
                           "rowspan": rs, "text": m["text"]})
    return head, cell_spans, n_levels


# ------------------------------------------------------------------ 主入口
def project(words, margin: float = 6.0, verbose: bool = False) -> dict | None:
    """把一组词切成"列对齐"的网格。

    返回 {"cells", "cells_raw", "bbox", "bounds", "header_rows", ...} 或 None。
    """
    rows = group_rows(words)
    if len(rows) < 2:
        return None
    body = [r for r in rows if len(r["w"]) >= 3 and numeric_ratio_of_words(r["w"]) >= 0.3]
    base = body if len(body) >= 2 else rows
    allw = [w for r in base for w in r["w"]]
    lo, hi = min(w[0] for w in allw) - margin, max(w[2] for w in allw) + margin
    bounds = column_bounds(base, lo=lo, hi=hi, verbose=verbose)
    if not bounds:
        return None
    grid, spans = build_grid(rows, bounds, drop_margin=15.0)
    grid, spans, top_trim, left_trim, right_trim = prune_edges(grid, spans, len(bounds) - 1)
    if len(grid) < 2 or len(grid[0]) < 2:
        return None
    raw = [list(r) for r in grid]
    k0 = left_trim
    k1 = len(bounds) - 1 - right_trim
    kept_bounds = bounds[k0:k1 + 1]

    # 表头：先试多级还原（有组标题时），否则退回单行纵向合并
    cell_spans, header_rows = [], 0
    body0 = None
    for i, r in enumerate(grid):
        f = _filled(r)
        if len(f) >= 2 and numeric_ratio_of_cells(f) >= 0.35:
            body0 = i
            break
    head = build_header(grid, spans, kept_bounds, body0 or 0)
    if head:
        hgrid, cell_spans, header_rows = head
        grid = hgrid + grid[body0:]
    else:
        grid, header_rows = merge_header(grid)

    kept = rows[top_trim:top_trim + len(raw)]
    kw = [w for r in kept for w in r["w"]
          if bounds[0] - 15 <= (w[0] + w[2]) / 2 <= bounds[-1] + 15]
    bbox = [round(bounds[k0], 2), round(min(w[1] for w in kw), 2),
            round(bounds[k1], 2), round(max(w[3] for w in kw), 2)] if kw else None
    return {"cells": grid, "cells_raw": raw, "bbox": bbox, "bounds": bounds,
            "header_rows": header_rows, "top_trim": top_trim,
            "left_trim": left_trim, "right_trim": right_trim,
            "cell_spans": cell_spans}
