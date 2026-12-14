# -*- coding: utf-8 -*-
"""解析编排器：文档画像 → 路由 → 引擎执行 → 原始输出 → 融合 → 质检。

用法示例：
  python 04_Pipeline/parsing_orchestrator.py --docs 004 010
  python 04_Pipeline/parsing_orchestrator.py --docs 005 --engines layout,ocr,table,figure,formula
  python 04_Pipeline/parsing_orchestrator.py --docs 004 --pages 1 2 --no-fuse

约束：
  - 只读 Original-literature/ 下的 PDF；
  - 所有输出写入 07_Outputs/（raw/<run_id>/…、processed/<DOC>/…、reports/<run_id>/…）；
  - 不触碰历史解析目录（文献文本提取/文献图片/文献表格/文献公式）。
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import traceback
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "03_Engines"))
sys.path.insert(0, str(ROOT / "05_Quality_Control"))
sys.path.insert(0, str(ROOT / "04_Pipeline"))

import pymupdf  # noqa: E402
import framework_core as core  # noqa: E402
import provenance_manager as prov  # noqa: E402
from layout_parser import parse_figures, profile_document  # noqa: E402
from text_parser import parse_document as parse_text  # noqa: E402
from table_parser import parse_document as parse_tables  # noqa: E402
from formula_parser import parse_document as parse_formulas  # noqa: E402
from mineru_parser import enrich_figures as mineru_fig_enrich  # noqa: E402
from mineru_parser import enrich_tables as mineru_enrich  # noqa: E402
from mineru_parser import load_figure_blocks as mineru_fig_blocks  # noqa: E402
from mineru_parser import attach_captions as mineru_attach  # noqa: E402
from mineru_parser import attach_orphan_captions as mineru_orphan  # noqa: E402
from mineru_parser import ensure_pages as mineru_pages  # noqa: E402
from mineru_parser import source_records as mineru_source  # noqa: E402
from mineru_parser import load_tables as mineru_tables  # noqa: E402
from ocr_parser import parse_document as parse_ocr  # noqa: E402
import completeness_check  # noqa: E402
import table_validation  # noqa: E402
import image_validation  # noqa: E402
import quality_report  # noqa: E402
import crosspage_merge  # noqa: E402
import make_corrections  # noqa: E402
import result_fusion  # noqa: E402
import export_view  # noqa: E402


def _dump_csv_table(rec: dict, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        for row in rec.get("cells") or []:
            w.writerow(row)


def _merge_ocr_lines(lines: list[tuple]) -> list[tuple]:
    """把 OCR 的"逐行框"合并成"段落块"，格式与 page.get_text("blocks") 一致。

    为什么必须合并：图区上界靠"块内 ≥40 字且字符密度>1.5"识别正文段落，
    而 OCR 单行只有 20–35 字，逐行传入时所有行都被判为"非正文"，
    图注上界因此一路退到页顶，把页眉框进图区（DOC-002 p22/p39 实测）。

    合并条件（保守，避免把图注粘进正文）：
      - 垂直间距 ≤ 0.45 × 行高（正文行距紧，图注与正文之间通常更大）；
      - 横向重叠 ≥ 60% 的较窄宽度。
    """
    out = []
    for ln in sorted(lines, key=lambda t: (t[1], t[0])):
        x0, y0, x1, y1, txt, no = ln
        if out:
            px0, py0, px1, py1, ptxt, pnos = out[-1]
            h = max(1.0, y1 - y0)
            gap = y0 - py1
            ov = min(x1, px1) - max(x0, px0)
            narrow = max(1.0, min(x1 - x0, px1 - px0))
            if -2 <= gap <= 0.45 * h and ov / narrow >= 0.6:
                out[-1] = (min(px0, x0), min(py0, y0), max(px1, x1), max(py1, y1),
                           (ptxt + "\n" + txt).strip(), pnos)
                continue
        out.append(ln)
    return [(x0, y0, x1, y1, txt, no, 0) for x0, y0, x1, y1, txt, no in out]


def _strip_has_ink(page, rect, dpi: int = 72, dark: int = 190, ratio: float = 0.004) -> bool:
    """判断一个小矩形内是否有墨迹（用于"这次收缩是不是把图形内容裁掉了"）。"""
    try:
        pix = page.get_pixmap(dpi=dpi, clip=rect, colorspace=pymupdf.csGRAY)
        data = pix.samples
        if not data:
            return False
        dark_px = sum(1 for b in data if b < dark)
        return dark_px / max(1, len(data)) > ratio
    except Exception:
        return True     # 判定不了就当作有内容，宁可不收缩


def _ink_any(page, rect, dpi: int = 144, dark: int = 190) -> bool:
    try:
        pix = page.get_pixmap(dpi=dpi, clip=rect, colorspace=pymupdf.csGRAY)
        return any(b < dark for b in pix.samples)
    except Exception:
        return False


def _ink_width_ratio(page, rect, dpi: int = 144, dark: int = 190) -> float:
    """条带内"有墨迹的列"占比：正文行接近 1，坐标轴/箭头/短标签远小于 1。"""
    try:
        pix = page.get_pixmap(dpi=dpi, clip=rect, colorspace=pymupdf.csGRAY)
    except Exception:
        return 1.0
    w, h, data = pix.width, pix.height, pix.samples
    if not w or not h:
        return 1.0
    cols = bytearray(w)
    for y in range(h):
        base = y * w
        for x in range(w):
            if data[base + x] < dark:
                cols[x] = 1
    return sum(cols) / w


def _trim_figure_top_text(doc, figures: list[dict], run_min: float = 30.0,
                          band_h_min: float = 9.0, band_h_max: float = 18.0,
                          pad: float = 3.0, max_ratio: float = 0.40,
                          zoom: float = 2.0, dark: int = 128) -> int:
    """把图框顶部**误划进来的正文行**切掉（只动上边，只用于 MinerU 来源的框）。

    起因：人工核对 GT 时发现 DOC-002 p22 图1-2 的 MinerU image 块上界在 465.9，
    而图形实际从 549.5 开始——中间夹着 3 行正文（471–483 / 491–505 / 514–526）。
    扫描件没有文字层，无法按字符判断，只能靠墨迹几何。

    判据（实测，非拍脑袋）：一个行带要**同时**满足三条才算正文行——
      1. 横向最长连续墨迹段 < run_min：正文由一个个汉字组成，连续段 ≈ 单字宽
         （图1-2 六行正文实测 10.0–11.0pt），而图形有框线/箭头（实测 176pt）；
      2. 带高 ≤ band_h_max：正文行高稳定在 11–15pt。DOC-002 p31 图2-1 顶部的
         `ΔG` 标签 + 纵轴是 35pt 高的带，只看第 1 条会被当成正文切掉；
      3. 带高 ≥ band_h_min：坐标轴刻度/短标签只有 6–7pt（DOC-005 p31 图3.3 顶部
         band[94,101] h=7.0），当正文切掉会把坐标轴顶线一起切掉。
    从上往下逐带检查，遇到第一个非正文带即为图形起点，上界下移到它上面。

    保守约束：只裁顶部；裁剪量 ≤ 框高的 max_ratio；必须真的遇到图形带才裁；
    一个正文带都没裁掉就不动。`_grow_figure_bbox` 不扩上边正是为了让位给这里。
    """
    trimmed = 0
    for r in figures:
        if r.get("bbox_source") != "mineru":
            continue
        if r.get("column_cut"):
            # 已按"邻栏正文列"切过右界，外扩会把它又撑回去（DOC-002 p3 实测 307→352）
            continue
        bb = list(r.get("bounding_box") or [])
        if len(bb) != 4:
            continue
        try:
            page = doc[r["page_number"] - 1]
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom),
                                  clip=pymupdf.Rect(bb), colorspace=pymupdf.csGRAY)
        except Exception:
            continue
        w, h, data = pix.width, pix.height, pix.samples
        if not w or not h:
            continue
        rows = []
        for y in range(h):
            base, cur, best, tot = y * w, 0, 0, 0
            for x in range(w):
                if data[base + x] < dark:
                    cur += 1
                    tot += 1
                else:
                    if cur > best:
                        best = cur
                    cur = 0
            if cur > best:
                best = cur
            rows.append((tot, best))
        bands, cur = [], None
        for y in range(h):
            if rows[y][0] > 0:
                cur = [y, y] if cur is None else [cur[0], y]
            elif cur is not None:
                bands.append(tuple(cur))
                cur = None
        if cur:
            bands.append(tuple(cur))
        merged = []
        for b in bands:
            if merged and b[0] - merged[-1][1] <= 2:
                merged[-1] = (merged[-1][0], b[1])
            else:
                merged.append(b)
        if not merged:
            continue
        text_bands, top = 0, None
        for a, b in merged:
            y0 = bb[1] + a / zoom
            y1 = bb[1] + (b + 1) / zoom
            seg = max(rows[y][1] for y in range(a, b + 1)) / zoom
            if seg >= run_min or (y1 - y0) > band_h_max or (y1 - y0) < band_h_min:
                top = y0
                break
            if a == 0:
                break              # 框顶就落在文字带中间：判不准，不动
            text_bands += 1
        if not text_bands or top is None:
            continue
        new_top = max(bb[1], top - pad)
        if new_top - bb[1] > max_ratio * (bb[3] - bb[1]):
            continue              # 裁得太多，多半是把图形当成了正文
        r["bbox_top_trim"] = [round(bb[1], 2), round(new_top, 2)]
        r["bounding_box"] = [bb[0], round(new_top, 2), bb[2], bb[3]]
        trimmed += 1
    return trimmed


def _render_figure_png(pg, r: dict, cfg: dict) -> None:
    """按 r["bounding_box"] 重渲染图并（默认）做裁后处理，回写 bbox/image_size。

    4.6（MinerU 收紧）与 4.65（扫描件外扩）都以"重新渲染"收尾，两处必须走同一套流程：
    否则要么丢掉裁后处理（正文被带进来），要么丢掉 MinerU 的收紧效果。
    """
    from PIL import Image
    from layout_parser.figures import _refine_crop
    fcfg = cfg.get("engines", {}).get("figure", {})
    dpi = int(fcfg.get("dpi", 300))
    box = list(r["bounding_box"])
    pix = pg.get_pixmap(dpi=dpi, clip=pymupdf.Rect(*box))
    img_p = core.out_root(cfg) / r["image_path"]
    if fcfg.get("trim", True):
        im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        blocks = [b for b in (pg.get_text("blocks") or [])]
        im2, bbox2, masked = _refine_crop(im, pg, box, blocks, float(fcfg.get("trim_margin_pt", 2.0)),
                                         gutter_cut=bool(fcfg.get("gutter_cut", False)))
        im2.save(str(img_p))
        if bbox2 != box:
            r["bbox_before_trim"] = [round(v, 2) for v in box]
            r["bounding_box"] = bbox2
        r["trim_masked_blocks"] = masked
        r["image_size"] = list(im2.size)
    else:
        _save_png(pix, img_p)
        r["image_size"] = [pix.width, pix.height]

def _drop_above_title(pdf, texts: list[dict], cfg: dict, notes: list[str]) -> list[dict]:
    """首页"上一篇残留"剔除：合排期刊页里，本文标题上方常排着上一篇的图与参考文献。

    只在**首页**、且找到"大字号 + 居中 + 位于页面下半"的标题时才动手：
      · 字号 ≥ 正文中位字号的 1.35 倍
      · 标题块横向居中（中心偏离页心 < 18% 页宽）且宽度 ≥ 40% 页宽
      · 标题上边缘在页面下半（> 0.45 页高）——单篇论文首页标题在顶部，不会命中
    命中后，标题以上的文本块不计入 IR，并在 notes 与质量报告里报数，便于复核。
    """
    if not texts or not bool((cfg.get("engines", {}).get("text", {}) or {}).get(
            "drop_above_title_on_first_page", False)):
        return texts
    try:
        doc = pymupdf.open(str(pdf))
    except Exception:
        return texts
    try:
        page = doc[0]
        H, W = page.rect.height, page.rect.width
        sizes = []
        blocks = [b for b in page.get_text("dict").get("blocks", []) if b.get("type") == 0]
        for b in blocks:
            for ln in b.get("lines", []):
                for sp in ln.get("spans", []):
                    if (sp.get("text") or "").strip():
                        sizes.append(round(float(sp["size"]), 1))
        if not sizes:
            return texts
        sizes.sort()
        med = sizes[len(sizes) // 2]
        tops = []
        for b in blocks:
            txt = " ".join("".join(sp["text"] for sp in ln.get("spans", []))
                           for ln in b.get("lines", [])).strip()
            if not txt or len(txt) > 200:
                continue
            mx = max((float(sp["size"]) for ln in b.get("lines", []) for sp in ln.get("spans", [])),
                     default=0)
            r = b["bbox"]
            w = r[2] - r[0]
            cx = (r[0] + r[2]) / 2
            if mx >= 1.35 * med and w >= 0.4 * W and abs(cx - W / 2) < 0.18 * W and r[1] > 0.45 * H:
                tops.append(r[1])
        if not tops:
            return texts
        cut = min(tops) - 2
        keep, dropped = [], 0
        for r in texts:
            b = r.get("bounding_box") or [0, 0, 0, 0]
            if r.get("page_number") == 1 and b[3] <= cut:
                dropped += 1
                continue
            keep.append(r)
        if dropped:
            notes.append(f"首页标题以上剔除 {dropped} 块（判定为上一篇残留，标题 y≈{cut:.0f}pt）")
        return keep
    finally:
        doc.close()


def _save_png(pix, path) -> None:
    """写 PNG 不用 `pix.save()`：MuPDF 会先删同名旧文件，而本机策略拒绝删除
    （`FzErrorSystem code=2: cannot remove file … Permission denied`），于是图区增强整步失败。
    改为截断写入同一路径，不涉及删除。"""
    from pathlib import Path as _P
    p = _P(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "wb") as f:
        f.write(pix.tobytes("png"))


def _right_column_x(page, fig_bbox: list[float], min_chars: int = 100) -> float | None:
    """返回图右侧"正文列"的左缘（若无则 None）。

    外扩是为了补回被切掉的坐标轴标签，但它不认识"栏"，会把右栏整列正文吞进来
    （DOC-002 p3：切到 307 后又扩回 352）。这里给出硬边界供外扩钳制。
    """
    best = None
    for b in page.get_text("blocks") or []:
        if len(b) < 5:
            continue
        x0, y0, x1, y1, txt = b[0], b[1], b[2], b[3], b[4] or ""
        if len(txt.strip()) < min_chars:
            continue
        if y1 < fig_bbox[1] + 2 or y0 > fig_bbox[3] - 2:
            continue
        if x0 < fig_bbox[2] - 2:
            continue
        best = x0 if best is None else min(best, x0)
    return best


def _grow_figure_bbox(doc, figures: list[dict], gap_max: float = 4.0,
                      step: float = 1.0, limit_lr: float = 45.0,
                      limit_top: float = 0.0) -> int:
    """把图框沿左/右扩到真实墨迹（**只用于扫描件**）。

    起因（人工核对 GT 时发现）：MinerU 的 image 块与"图注上方推算"的框都会偏窄 ——
    DOC-002 p22 的流程图右边缘差 5pt，p31 的自由能曲线左侧 `ΔG` 标签与右侧 `τ` 轴
    被整个切在框外（左右各差 33/52pt）。

    做法：逐边向外 1pt 试探，遇到连续 gap_max 的空白即停。

    **上边默认不扩**（limit_top=0）：上边界外常紧邻正文，扩一点就会吃掉一行字
    （p22 图1-2 实测多吃 1 行）。上界的问题属于"框本来就把正文划进来"，
    不是"框太窄"，要在来源端解决，不能靠扩。
    下边也不扩：图注就在图下方，扩必然吃字。
    文字层 PDF 不走这里（已用嵌入图像 bbox，见 profile._bbox_from_images）。
    """
    grew = 0
    for r in figures:
        try:
            page = doc[r["page_number"] - 1]
        except Exception:
            continue
        if r.get("column_cut"):
            # 已按"邻栏正文列"切过右界，外扩会把它又撑回去（DOC-002 p3 实测 307→352）
            continue
        bb = list(r.get("bounding_box") or [])
        if len(bb) != 4:
            continue
        W, H = page.rect.width, page.rect.height
        before = list(bb)
        for name, idx, sign, lim in (("left", 0, -1, limit_lr), ("right", 2, 1, limit_lr),
                                     ("top", 1, -1, limit_top)):
            cur, blank, moved = bb[idx], 0.0, 0.0
            while blank < gap_max and moved < lim:
                nxt = cur + sign * step
                if nxt < 2 or nxt > (W if name == "right" else H) - 2:
                    break
                if name == "top":
                    strip = pymupdf.Rect(bb[0], min(nxt, cur) - 0.5, bb[2], max(nxt, cur) + 0.5)
                    if _ink_width_ratio(page, strip) > 0.6:
                        break                      # 满宽墨迹 = 正文行，立刻停
                    hit = _ink_any(page, strip)
                else:
                    strip = pymupdf.Rect(min(nxt, cur) - 0.5, bb[1] + 2,
                                         max(nxt, cur) + 0.5, bb[3] - 2)
                    hit = _ink_any(page, strip)
                if hit:
                    bb[idx] = nxt
                    blank = 0.0
                    moved += abs(step)
                else:
                    blank += step
                cur = nxt
        col_x = _right_column_x(page, before)
        if col_x is not None and bb[2] > col_x - 2:
            bb[2] = col_x - 2                      # 不得越过右侧正文列左缘
        if [round(v, 1) for v in bb] != [round(v, 1) for v in before]:
            r["bbox_before_grow"] = [round(v, 2) for v in before]
            r["bounding_box"] = [round(v, 2) for v in bb]
            r["bbox_grown"] = [round(a - b, 1) for a, b in zip(bb, before)]
            grew += 1
    return grew


def _guard_figure_shrink(doc, figures: list[dict]) -> int:
    """阻止 MinerU 的框把图形内容裁掉。

    MinerU 的 image 块有时不含"面板标题行"（DOC-101 p2 Fig.2 的
    `CONVENTIONAL ORIENTCORE 0.35 mm` 一行就被排除在外），直接采用会丢掉内容。
    规则：某条边比原框内缩时，只有满足下列之一才允许内缩 ——
      a) 新边落在页面页边带内（上 10% / 下 8% / 左右 4%），即裁掉的是页眉页脚；
      b) 被裁掉的条带没有墨迹（纯白边）。
    否则该边回退到原框（原框存于 bbox_detected）。
    """
    fixed = 0
    for r in figures:
        if r.get("bbox_source") != "mineru" or not r.get("bbox_detected"):
            continue
        page = doc[r["page_number"] - 1]
        W, H = page.rect.width, page.rect.height
        old, new = r["bbox_detected"], list(r["bounding_box"])
        bands = {"top": (0.10, lambda y: y < H * 0.10),
                 "bottom": (0.08, lambda y: y > H * 0.92),
                 "left": (0.04, lambda x: x < W * 0.04),
                 "right": (0.04, lambda x: x > W * 0.96)}
        changed = False
        checks = [
            ("top", 1, lambda o, n: n > o + 0.5, lambda o, n: pymupdf.Rect(new[0], o, new[2], n)),
            ("bottom", 3, lambda o, n: n < o - 0.5, lambda o, n: pymupdf.Rect(new[0], n, new[2], o)),
            ("left", 0, lambda o, n: n > o + 0.5, lambda o, n: pymupdf.Rect(o, new[1], n, new[3])),
            ("right", 2, lambda o, n: n < o - 0.5, lambda o, n: pymupdf.Rect(n, new[1], o, new[3])),
        ]
        for name, idx, shrunk, strip in checks:
            if not shrunk(old[idx], new[idx]):
                continue
            if bands[name][1](new[idx]):
                continue                      # 裁的是页边带：允许
            if _strip_has_ink(page, strip(old[idx], new[idx])):
                new[idx] = old[idx]           # 有墨迹：回退该边
                changed = True
        if changed:
            r["bounding_box"] = [round(v, 2) for v in new]
            r["shrink_guard"] = "reverted"
            fixed += 1
    return fixed


def parse_one(doc: str, cfg: dict, ctx: core.RunContext, pages: list[int] | None,
              engines_override: list[str] | None, pdf_path: Path | None = None) -> dict:
    document_id = core.doc_id(doc)
    pdf = Path(pdf_path) if pdf_path else core.find_pdf(core.resolve(cfg, "original_pdf_dir"), doc)
    if not pdf.is_file():
        raise FileNotFoundError(pdf)

    t0 = __import__("time").time()
    profile = profile_document(pdf, cfg, max_pages=(pages[-1] if pages else 0),
                               document_id=document_id)
    engines = engines_override or profile["classification"]["suggested_engines"]
    if cfg.get("_force_ocr") and "ocr" not in engines:
        # --ocr：强制把 OCR 通道加进本文档的路由（文字层文档的 R4 路由本来不含 ocr）
        engines = [*engines, "ocr"]
    out_dir = ctx.out_dir(document_id)
    (out_dir / "doc_profile.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    ctx.add_output(out_dir / "doc_profile.json", "doc_profile", document_id)

    texts, tables, figures, formulas, ocr_texts = [], [], [], [], []
    notes = []
    has_text_layer = False

    # 1) 文本层
    page_texts = {}
    if "text" in engines:
        r = parse_text(pdf, cfg, ctx, pages=pages, document_id=document_id)
        texts = r["records"]
        texts = _drop_above_title(pdf, texts, cfg, notes)
        has_text_layer = bool(texts)
        page_texts = r["page_texts"]
        core.write_jsonl(out_dir / "text.jsonl", texts)
        ctx.add_output(out_dir / "text.jsonl", "text", document_id, len(texts))

    # 2) OCR：仅补"无文本"的页（扫描件）
    if "ocr" in engines:
        target = pages or list(range(1, profile["page_count"] + 1))
        if "text" in engines:
            empty = [p for p in target if not core.norm_ws(page_texts.get(p, ""))]
        else:
            empty = target
        if empty:
            try:
                ocr_texts = parse_ocr(pdf, cfg, ctx, pages=empty, document_id=document_id)
                for rec in ocr_texts:
                    page_texts.setdefault(rec["page_number"], "")
                    page_texts[rec["page_number"]] += (rec.get("processed_content") or "")
                core.write_jsonl(out_dir / "ocr.jsonl", ocr_texts)
                ctx.add_output(out_dir / "ocr.jsonl", "ocr", document_id, len(ocr_texts))
                # OCR 文本必须并入 texts，否则融合阶段只看到表/图：
                # 扫描件的全部正文（DOC-002 有 2850 块）会从 IR 里凭空消失，
                # 下游按 IR 统计会得到"72 页只有 47 个元素"。
                if not texts:
                    texts = list(ocr_texts)
                    core.write_jsonl(out_dir / "text.jsonl", texts)
                    ctx.add_output(out_dir / "text.jsonl", "text", document_id, len(texts))
            except Exception as e:
                notes.append(f"OCR skipped: {type(e).__name__}: {e}")

    # 3) 表格
    if "table" in engines:
        try:
            tables = parse_tables(pdf, cfg, ctx, pages=pages, document_id=document_id)
            core.write_jsonl(out_dir / "tables.jsonl", tables)
            ctx.add_output(out_dir / "tables.jsonl", "table", document_id, len(tables))
            for r in tables:
                _dump_csv_table(r, core.out_root(cfg) / "processed" / document_id / "tables" / f"{r['element_id']}.csv")
        except Exception as e:
            notes.append(f"table failed: {type(e).__name__}: {e}")
            traceback.print_exc()

    # 4) 图
    if "figure" in engines:
        try:
            # 扫描件没有文字层，图注只能来自 OCR 文本：把 OCR 记录按"页号→块元组"整理后注入
            # （块格式与 page.get_text("blocks") 一致：(x0,y0,x1,y1,text,block_no,0)）。
            # 坐标需换算：OCR 在 200 dpi 位图上取框，而 PDF 是 pt，比例 = 200/72。
            blocks_by_page = {}
            if ocr_texts and not has_text_layer:
                scale = 72.0 / float(cfg.get("engines", {}).get("ocr", {}).get("dpi", 200) or 200)
                lines = {}
                for i, rec in enumerate(ocr_texts, 1):
                    bb = rec.get("bounding_box") or []
                    if len(bb) != 4:
                        continue
                    lines.setdefault(rec["page_number"], []).append(
                        (bb[0] * scale, bb[1] * scale, bb[2] * scale, bb[3] * scale,
                         (rec.get("processed_content") or "").strip(), i))
                blocks_by_page = {pno: _merge_ocr_lines(v) for pno, v in lines.items()}
            figures = parse_figures(pdf, cfg, ctx, pages=pages, document_id=document_id,
                                    blocks_by_page=blocks_by_page or None)
            core.write_jsonl(out_dir / "figures.jsonl", figures)
            ctx.add_output(out_dir / "figures.jsonl", "figure", document_id, len(figures))
            if blocks_by_page:
                notes.append(f"图注锚点来自 OCR 文本（{len(ocr_texts)} 块，{len(blocks_by_page)} 页）")
        except Exception as e:
            notes.append(f"figure failed: {type(e).__name__}: {e}")
            traceback.print_exc()

    # 4.5) MinerU 内容增强（仅当开启）：只替换表格 cells，不接管坐标与文本
    mineru_stat = None
    needs_mineru = bool(profile["classification"].get("fullpage_image_ratio", 0) >= 0.5)
    if cfg.get("engines", {}).get("mineru", {}).get("enabled") and tables and needs_mineru:
        try:
            cands = mineru_tables(pdf, cfg, document_id, want=pages)
            core.write_jsonl(out_dir / "mineru.jsonl", cands)
            ctx.add_output(out_dir / "mineru.jsonl", "mineru", document_id, len(cands))
            mineru_stat = mineru_enrich(tables, cands)
            core.write_jsonl(out_dir / "tables.jsonl", tables)   # 覆盖为增强后的版本
            for r in tables:
                _dump_csv_table(r, core.out_root(cfg) / "processed" / document_id / "tables" / f"{r['element_id']}.csv")
            notes.append(f"MinerU 表增强：{mineru_stat}")
        except Exception as e:
            notes.append(f"mineru failed: {type(e).__name__}: {e}")

    # 4.55) MinerU 作为"来源"：仅当框架自身产出为 0 且本页确无文字层可用
    if cfg.get("engines", {}).get("mineru", {}).get("enabled") and needs_mineru:
        try:
            if not tables:
                src = mineru_source(pdf, cfg, document_id, "table", pages=pages)
                for r in src:
                    cells = r["cells"]
                    prov = core.provenance(document_id, r["page"], "mineru_table",
                                           "2.7.6", ctx.run_id, r["source_file_hash"], bbox=r["bbox"])
                    tables.append(core.make_record(
                        core.element_id(document_id, r["page"], "table", r["seq"]), "table", prov,
                        original_content=cells, processed_content=cells,
                        quality_status="B", review_status="pending",
                        n_rows=r["n_rows"], n_cols=r["n_cols"], cells=cells,
                        channel="mineru_source", score=None,
                        table_title=r.get("caption") or None,
                        table_number=(core.caption_number(r.get("caption") or "") or (None, None))[1],
                        caption_bbox=None, continuation=False,
                        content_source="mineru", confidence_extraction=None,
                    ))
                if tables:
                    core.write_jsonl(out_dir / "tables.jsonl", tables)
                    for r in tables:
                        _dump_csv_table(r, core.out_root(cfg) / "processed" / document_id / "tables" / f"{r['element_id']}.csv")
                    notes.append(f"MinerU 作为表格来源：{len(tables)} 张（框架自身检出 0）")
            if not figures:
                src = mineru_source(pdf, cfg, document_id, "figure", pages=pages)
                dpi = int(cfg.get("engines", {}).get("figure", {}).get("dpi", 300))
                fig_dir = ctx.out_dir("figures", document_id)
                _d = __import__("pymupdf").open(str(pdf))
                for r in src:
                    eid = core.element_id(document_id, r["page"], "figure", r["seq"])
                    pix = _d[r["page"] - 1].get_pixmap(dpi=dpi, clip=__import__("pymupdf").Rect(*r["bbox"]))
                    img = fig_dir / f"{eid}.png"
                    _save_png(pix, img)
                    prov = core.provenance(document_id, r["page"], "mineru_image",
                                           "2.7.6", ctx.run_id, r["source_file_hash"], bbox=r["bbox"])
                    has_cap = bool(r.get("number"))
                    figures.append(core.make_record(
                        eid, "figure", prov,
                        original_content=r.get("caption") or None, processed_content=None,
                        quality_status="B" if has_cap else "C", review_status="pending",
                        figure_number=r.get("number"), caption=r.get("caption") or None,
                        caption_bbox=r.get("caption_bbox"),
                        caption_source="mineru" if has_cap else None,
                        image_path=core.rel_path(img, cfg), image_size=[pix.width, pix.height],
                        bbox_source="mineru", content_source="mineru",
                    ))
                _d.close()
                if figures:
                    numbered = sum(1 for x in figures if x.get("figure_number"))
                    core.write_jsonl(out_dir / "figures.jsonl", figures)
                    notes.append(f"MinerU 作为图区来源：{len(figures)} 张（其中 {numbered} 张带编号/题注，来自 MinerU 的 image_caption）")
        except Exception as e:
            notes.append(f"mineru source failed: {type(e).__name__}: {e}")

    # 4.6) MinerU 图区收紧（只替换"高度重合且裁不掉内容"的框）
    if cfg.get("engines", {}).get("mineru", {}).get("enabled") and figures:
        try:
            if profile["classification"].get("fullpage_image_ratio", 0) >= 0.5:
                fblocks = mineru_fig_blocks(pdf, cfg, document_id, want=pages)
                fstat = mineru_fig_enrich(figures, fblocks)
                if fstat.get("tightened"):
                    import pymupdf as _mu
                    dpi = int(cfg.get("engines", {}).get("figure", {}).get("dpi", 300))
                    d2 = _mu.open(str(pdf))
                    reverted = _guard_figure_shrink(d2, figures)
                    if reverted:
                        fstat["shrink_reverted"] = reverted
                    # MinerU 的 image 块会紧贴墨迹内侧，把坐标轴/箭头/边框切掉几个 pt
                    fstat["grown"] = _grow_figure_bbox(d2, figures)
                    # 上界把正文行划进来时往回切（DOC-002 p22 图1-2 实测吃 3 行）
                    fstat["top_trimmed"] = _trim_figure_top_text(d2, figures)
                    for r in figures:
                        if r.get("bbox_source") != "mineru":
                            continue
                        _render_figure_png(d2[r["page_number"] - 1], r, cfg)
                    d2.close()
                core.write_jsonl(out_dir / "figures.jsonl", figures)
                notes.append(f"MinerU 图区收紧：{fstat}")
        except Exception as e:
            notes.append(f"mineru figure failed: {type(e).__name__}: {e}")

    # 4.65) 扫描件图区外扩：人工核对 GT 时发现坐标轴标签/箭头被切在框外
    #       （DOC-002 p22 右边缘差 5pt、p31 左侧 ΔG 与右侧 τ 轴被整块切掉）。
    #       必须放在 4.6 之后——否则 MinerU 换框会再次覆盖扩好的边。
    #       下边不扩：图注就在图下方，扩必然吃字。
    if profile["classification"].get("fullpage_image_ratio", 0) >= 0.5 and figures:
        try:
            d3 = pymupdf.open(str(pdf))
            n_grow = _grow_figure_bbox(d3, figures)
            if n_grow:
                for r in figures:
                    if not r.get("image_path") or not r.get("bbox_grown"):
                        continue
                    # 外扩后按新框重渲染；_render_figure_png 会顺带做裁后处理，
                    # 否则"扩"会把遮文字/收白边的结果整个覆盖掉（DOC-001 p1 实测）。
                    _render_figure_png(d3[r["page_number"] - 1], r, cfg)
                    r.pop("bbox_grown", None)
            d3.close()
            if n_grow:
                core.write_jsonl(out_dir / "figures.jsonl", figures)
                notes.append(f"图区外扩：{n_grow} 张（补回坐标轴标签/箭头）")
        except Exception as e:
            notes.append(f"figure grow failed: {type(e).__name__}: {e}")

    # 4.7) 题注兜底：给"有图区但没有编号"的记录补题注（仅填空，不覆盖已有）
    if cfg.get("engines", {}).get("mineru", {}).get("enabled") and figures and needs_mineru:
        try:
            if any(not f.get("figure_number") for f in figures):
                units = mineru_source(pdf, cfg, document_id, "figure", pages=pages)
                cstat = mineru_attach(figures, units)
                if cstat.get("filled"):
                    core.write_jsonl(out_dir / "figures.jsonl", figures)
                    notes.append(f"MinerU 题注回填：{cstat}")
        except Exception as e:
            notes.append(f"mineru caption failed: {type(e).__name__}: {e}")

    # 4.75) 孤立题注：题注被排到下一页顶部（图体不跨页）
    if cfg.get("engines", {}).get("mineru", {}).get("enabled") and figures and needs_mineru:
        try:
            if any(not f.get("figure_number") for f in figures):
                pdata = mineru_pages(pdf, cfg, document_id, want=pages)
                ostat = mineru_orphan(figures, pdata)
                if ostat.get("filled"):
                    core.write_jsonl(out_dir / "figures.jsonl", figures)
                    notes.append(f"孤立题注回填：{ostat}")
        except Exception as e:
            notes.append(f"mineru orphan caption failed: {type(e).__name__}: {e}")

    # 4.8) 跨页图拼接（图体分居两页、题注只在下半段那一页）
    if figures:
        try:
            cstat = crosspage_merge.merge_crosspage(figures, pdf, cfg)
            if cstat.get("merged"):
                core.write_jsonl(out_dir / "figures.jsonl", figures)
                notes.append(f"跨页图拼接：{cstat['merged']} 组")
        except Exception as e:
            notes.append(f"crosspage merge failed: {type(e).__name__}: {e}")

    # 5) 公式
    if "formula" in engines:
        try:
            formulas = parse_formulas(pdf, cfg, ctx, pages=pages, document_id=document_id)
            core.write_jsonl(out_dir / "formulas.jsonl", formulas)
            ctx.add_output(out_dir / "formulas.jsonl", "formula", document_id, len(formulas))
        except Exception as e:
            notes.append(f"formula failed: {type(e).__name__}: {e}")
            traceback.print_exc()

    # 6) 质检
    # 扫描件里 texts 已经是 ocr_texts 的副本，二者不能相加（否则 2850 变 5700，
    # 且质检的重复检测会把整篇正文判成重复）
    all_recs = texts + ([] if not has_text_layer else ocr_texts) + tables + figures + formulas
    comp = completeness_check.check(document_id, profile, all_recs, page_texts)
    if pages:                      # 部分页运行：覆盖率不具意义，单独标记
        comp["partial_pages"] = pages
        comp["issues"] = [i for i in comp["issues"] if i["code"] != "TEXT_PAGE_GAP"]
        comp["status"] = "C" if any(i["level"] in {"error", "warn"} for i in comp["issues"]) else "A"
    tv = table_validation.validate(all_recs)
    iv = image_validation.validate(all_recs, {**cfg, "_framework_root": str(core.FRAMEWORK_ROOT)})
    q = {"completeness": comp, "tables": tv, "figures": iv,
         "formulas": len(formulas), "notes": notes}
    (out_dir / "quality.json").write_text(json.dumps(q, ensure_ascii=False, indent=2), encoding="utf-8")
    ctx.add_output(out_dir / "quality.json", "quality", document_id)

    return {"document_id": document_id, "doc_type": profile["classification"]["doc_type"],
            "engines": engines, "pages": profile["page_count"],
            "texts": len(texts) if has_text_layer else len(ocr_texts),
            "tables": len(tables),
            "figures": len(figures), "formulas": len(formulas),
            "counts": dict(Counter(r["element_type"] for r in all_recs)),
            "mineru": mineru_stat, "notes": notes,
            "elapsed_s": round(__import__("time").time() - t0, 1)}


def _load_pdf_map(path: str | Path) -> dict[str, Path]:
    """读取外部语料映射表：CSV，列 document_id,pdf_path（相对路径按该 CSV 所在目录解析）。"""
    p = Path(path)
    base = p.parent
    out: dict[str, Path] = {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            raw_id = (row.get("document_id") or row.get("doc") or "").strip()
            raw_pdf = (row.get("pdf_path") or row.get("path") or "").strip()
            if not raw_id or not raw_pdf:
                continue
            num = raw_id.replace("DOC-", "").strip()
            pdf = Path(raw_pdf)
            out[str(num).zfill(3)] = (pdf if pdf.is_absolute() else (base / pdf)).resolve()
    if not out:
        raise ValueError(f"pdf-map 为空或缺少 document_id/pdf_path 列：{p}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="")
    ap.add_argument("--docs", nargs="*", default=[], help="文献编号，如 004 010；空=全部")
    ap.add_argument("--pages", nargs="*", type=int, default=None, help="只解析指定页（1-based）")
    ap.add_argument("--engines", default="", help="覆盖路由，逗号分隔：layout,text,ocr,table,figure,formula")
    ap.add_argument("--pdf-dir", default="", help="覆盖配置里的 original_pdf_dir（外部语料目录）")
    ap.add_argument("--pdf-map", default="", help="外部语料映射 CSV：document_id,pdf_path")
    ap.add_argument("--outputs-root", default="", help="覆盖配置里的 outputs_root（绝对路径或相对框架目录）")
    ap.add_argument("--mineru", action="store_true", help="启用 MinerU 做表格内容增强（需已装 MinerU 环境）")
    ap.add_argument("--ocr", action="store_true",
                    help="对无文字层的页调用外部 PaddleOCR（需 environments.ocr 指向 OCR 环境）")
    ap.add_argument("--corrections", action="store_true", help="融合后生成表格校对表 processed/<DOC>/corrections.csv")
    ap.add_argument("--run-id", default="")
    ap.add_argument("--no-fuse", action="store_true")
    ap.add_argument("--no-report", action="store_true")
    ap.add_argument("--export", action="store_true",
                    help="额外产出交付视图（每篇一个文件夹：正文 txt / 表 csv / 图 公式截图 / 逐页可视化）")
    ap.add_argument("--export-dir", default="", help="交付视图输出根；空=配置 paths.deliverable_dir")
    a = ap.parse_args()

    cfg = core.load_config(a.config or None)
    cfg["_framework_root"] = str(core.FRAMEWORK_ROOT)
    if a.pdf_dir:
        cfg.setdefault("paths", {})["original_pdf_dir"] = str(Path(a.pdf_dir).resolve())
    if a.outputs_root:
        cfg.setdefault("paths", {})["outputs_root"] = str(Path(a.outputs_root).resolve())
    if a.mineru:
        cfg.setdefault("engines", {}).setdefault("mineru", {})["enabled"] = True
    if a.ocr:
        cfg.setdefault("engines", {}).setdefault("ocr", {})["allow_external"] = True
        cfg["_force_ocr"] = True

    pdf_dir = core.resolve(cfg, "original_pdf_dir")
    pdf_map = _load_pdf_map(a.pdf_map) if a.pdf_map else {}
    if a.docs:
        docs = [str(d).replace("DOC-", "").strip() for d in a.docs]
    elif pdf_map:
        docs = sorted(pdf_map)
    else:
        found = sorted(pdf_dir.glob("文献*.pdf")) or sorted(
            p for p in pdf_dir.glob("*.pdf") if p.stem.isdigit())
        docs = [p.stem.replace("文献", "") for p in found]
    docs = [str(d).zfill(3) for d in docs]
    engines = [e.strip() for e in a.engines.split(",") if e.strip()] or None

    params = {"docs": docs, "pages": a.pages, "engines_override": engines,
              "dpi": cfg.get("engines", {}).get("figure", {}).get("dpi"),
              "config": cfg.get("_config_path"),
              "pdf_map": {k: str(v) for k, v in pdf_map.items()} if pdf_map else None}
    try:
        ctx = prov.create_run(cfg, [core.doc_id(d) for d in docs], params=params,
                              parser="parsing_orchestrator", run_id=a.run_id or None,
                              pdf_paths={core.doc_id(k): v for k, v in pdf_map.items()} or None)
    except FileNotFoundError as e:
        # 编号打错/语料不在约定目录时，RunContext 初始化阶段就会找不到 PDF，
        # 别再抛一屏 traceback：直接告诉人"缺哪个编号、去哪找"
        print(f"[无法开始] {e}")
        print(f"  语料目录：{core.resolve(cfg, 'original_pdf_dir')}")
        print("  检查 --docs 的编号，或用 --pdf-dir 指定语料目录、--pdf-map 指定映射表。")
        raise SystemExit(2)
    print(f"run_id = {ctx.run_id}")
    print(f"outputs_root = {core.out_root(cfg)}")
    results = []
    try:
        for d in docs:
            try:
                r = parse_one(d, cfg, ctx, a.pages, engines, pdf_path=pdf_map.get(d))
            except Exception as e:
                traceback.print_exc()
                if isinstance(e, PermissionError):
                    # 桌面/文档/用户目录、系统盘根目录常被系统策略拒绝（WinError 5）
                    print("[提示] 输出目录不可写：把 --outputs-root 指到普通磁盘目录"
                          "（不要用桌面/文档/用户目录或系统盘根）。")
                ctx.note(f"{d}: {type(e).__name__}: {e}")
                r = {"document_id": core.doc_id(d), "error": f"{type(e).__name__}: {e}"}
            results.append(r)
            print(json.dumps(r, ensure_ascii=False))
        status = "success" if all("error" not in r for r in results) else "partial"
        try:
            ctx.finish(status)
        except Exception as e:
            print(f"[警告] run.json 写入失败（{type(e).__name__}: {e}），本次运行不完整")
    except Exception:
        try:
            ctx.finish("failed")
        except Exception:
            pass
        raise

    if not a.no_fuse:
        rep = result_fusion.fuse_run(ctx.dir, core.out_root(cfg) / "processed")
        print(f"fusion -> {core.out_root(cfg) / 'processed'}（{len(rep['documents'])} 篇）")
    # 校对表：只在指定 --corrections 时生成（默认不产出，避免每次运行都堆文件）
    if a.corrections:
        ir = core.out_root(cfg) / "processed" / "ir.jsonl"
        for d in docs:
            did = core.doc_id(d)
            try:
                st = make_corrections.build(ir, core.out_root(cfg) / "processed" / did, did)
                print(f"corrections -> {st['file']}（{st['rows']} 行，可自动建议 {st['auto_suggested']}）")
            except Exception as e:
                print(f"corrections failed {did}: {type(e).__name__}: {e}")

    if not a.no_report:
        ok_n = sum(1 for r in results if "error" not in r)
        if ok_n == 0:
            # 全篇失败时不要产出"文档数 0 / 问题清单 无"的空报告：
            # 那种报告读起来像"一切正常"，实际是根本没解析成功（踩过：输出目录不可写）。
            print("[跳过报告] 本次没有任何成功文档（全部报错），不生成空报告；"
                  "每篇的 error 见上面输出。")
        else:
            summary, md = quality_report.from_run(ctx.run_id, cfg)
            rdir = core.out_root(cfg) / "reports" / ctx.run_id
            rdir.mkdir(parents=True, exist_ok=True)
            (rdir / "quality.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
            (rdir / "quality.md").write_text(md, encoding="utf-8")
            print(f"report -> {rdir / 'quality.md'}")

    if a.export:
        try:
            rep = export_view.export_run(ctx.dir, cfg,
                                         Path(a.export_dir).resolve() if a.export_dir else None)
            print(f"deliverables -> {rep['dest']}（{len(rep['documents'])} 篇）")
        except Exception as e:
            print(f"export failed: {type(e).__name__}: {e}")
    print(f"\n完成：{len(results)} 篇；run={ctx.run_id}")


if __name__ == "__main__":
    main()
