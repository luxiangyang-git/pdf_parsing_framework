# -*- coding: utf-8 -*-
"""版面解析引擎：文档画像（类型判定）、图注定位、图区推断。

只读 PDF，不改动任何文件。输出均为纯 Python 结构（dict/list），供流水线路由与非文本引擎使用。
"""
from __future__ import annotations

import re
from pathlib import Path

import pymupdf

import framework_core as core

TEXT_BLOCK_TYPES = (0,)


def _lines_of_drawings(drawings) -> int:
    n = 0
    for d in drawings:
        r = d.get("rect")
        if not r:
            continue
        if r.width <= 1.5 and r.height > 8:
            n += 1
        elif r.height <= 1.5 and r.width > 8:
            n += 1
    return n


def page_profile(page, cfg: dict) -> dict:
    """单页画像。"""
    text = page.get_text("text") or ""
    blocks = page.get_text("blocks") or []
    text_blocks = [b for b in blocks if len(b) >= 7 and b[6] == 0]
    images = page.get_images(full=True)
    page_area = max(1.0, page.rect.width * page.rect.height)
    full_img = 0
    try:
        for info in page.get_image_info():
            x0, y0, x1, y1 = info["bbox"]
            if (x1 - x0) * (y1 - y0) >= page_area * 0.7:
                full_img = 1
                break
    except Exception:
        pass
    drawings = page.get_drawings()
    captions = []
    seen = set()
    for b in text_blocks:
        t = (b[4] or "").strip()
        if IN_TEXT_REF.match(t):          # "图1 为/所示/表明/可以…" 是正文引用，不是图注
            continue
        hit = core.caption_number(t)
        if hit and len(t) <= 400 and (hit[0], hit[1]) not in seen:
            seen.add((hit[0], hit[1]))
            captions.append({"kind": hit[0], "number": hit[1], "text": t[:120],
                             "bbox": [round(v, 2) for v in b[:4]]})
    widths = [b[2] - b[0] for b in text_blocks]
    # 双栏判据（2026-12-07 修订）：必须有足够多"窄块"，且窄块分布在左右两半且数量可比。
    # 旧判据只看相邻块 x0 的最大间隔，会被单栏文档的缩进（表格、条款编号）误判为双栏
    # —— 已在 test-2/References/05.pdf（中文单栏企业标准）复现：旧判据 two_column_ratio=0.909。
    # 新判据在该文件上为 0.00，在 004/010/013/101 四篇真双栏上为 1.00/1.00/0.75/1.00。
    two_col = False
    if len(text_blocks) >= 8:
        narrow = [b for b in text_blocks if (b[2] - b[0]) < page.rect.width * 0.55]
        if len(narrow) >= 0.4 * len(text_blocks):
            mid = page.rect.width * 0.5
            left = sum(1 for b in narrow if (b[0] + b[2]) / 2 < mid)
            right = len(narrow) - left
            if left >= 4 and right >= 4:
                two_col = min(left, right) / max(left, right) >= 0.4
    return {
        "page_number": page.number + 1,
        "width": round(page.rect.width, 2),
        "height": round(page.rect.height, 2),
        "rotation": page.rotation,
        "chars": len(core.norm_ws(text)),
        "text_blocks": len(text_blocks),
        "median_block_width": round(sorted(widths)[len(widths) // 2], 2) if widths else 0.0,
        "images": len(images),
        "full_image": full_img,
        "drawings": len(drawings),
        "line_drawings": _lines_of_drawings(drawings),
        "captions": captions,
        "two_column_hint": two_col,
        "is_blank": len(core.norm_ws(text)) == 0 and len(images) == 0,
    }


def classify_document(pages: list[dict], cfg: dict) -> dict:
    """按页画像判定文档类型与建议路由。规则见 02_Configuration/routing_rules.yaml。"""
    th = cfg.get("thresholds", {})
    n = max(1, len(pages))
    chars = [p["chars"] for p in pages]
    chars_sorted = sorted(chars)
    median_chars = chars_sorted[len(chars_sorted) // 2]
    empty_ratio = sum(1 for c in chars if c == 0) / n
    img_pages = sum(1 for p in pages if p["images"] > 0) / n
    line_pages = sum(1 for p in pages if p["line_drawings"] > 5) / n
    two_col = sum(1 for p in pages if p["two_column_hint"]) / n
    full_img_ratio = sum(1 for p in pages if p.get("full_image")) / n

    scanned_chars = th.get("scanned_median_chars", 50)
    text_chars = th.get("text_median_chars", 200)

    if median_chars < scanned_chars and img_pages >= 0.8:
        doc_type = "scanned"
    elif median_chars >= text_chars and empty_ratio <= 0.2:
        doc_type = "text_layer"
    elif median_chars >= scanned_chars:
        doc_type = "hybrid"
    else:
        doc_type = "low_text"

    engines = ["layout", "text"]
    if doc_type in {"scanned", "low_text"}:
        engines = ["layout", "ocr", "table", "figure", "formula"]
    elif doc_type == "hybrid":
        engines = ["layout", "text", "ocr", "table", "figure", "formula"]
    else:
        engines = ["layout", "text", "table", "figure", "formula"]
        if two_col >= 0.5:
            engines.append("layout_order")

    return {
        "doc_type": doc_type,
        "median_chars_per_page": median_chars,
        "empty_page_ratio": round(empty_ratio, 3),
        "image_page_ratio": round(img_pages, 3),
        "line_page_ratio": round(line_pages, 3),
        "two_column_ratio": round(two_col, 3),
        "fullpage_image_ratio": round(full_img_ratio, 3),
        "suggested_engines": engines,
        "reasons": {
            "scanned_threshold": scanned_chars,
            "text_threshold": text_chars,
            "rule": "median_chars<img_pages/single_col/complex → doc_type",
        },
    }


def profile_document(pdf_path: str | Path, cfg: dict, max_pages: int = 0,
                     document_id: str | None = None) -> dict:
    """整篇画像：逐页指标 + 类型判定 + 图注清单。"""
    p = Path(pdf_path)
    doc = pymupdf.open(str(p))
    pages = []
    try:
        for i, page in enumerate(doc):
            if max_pages and i >= max_pages:
                break
            pages.append(page_profile(page, cfg))
        meta = doc.metadata or {}
        page_count = doc.page_count
    finally:
        doc.close()
    cls = classify_document(pages, cfg)
    try:
        from .routing import route
        routed = route(pages, cfg)
        cls = {**cls, "doc_type": routed["doc_type"],
               "suggested_engines": routed["engines"],
               "matched_rule": routed["matched_rule"],
               "routing_note": routed.get("note", ""),
               "profile_stats": routed["stats"]}
    except Exception as e:  # 规则文件缺失/写错时退回内置逻辑，并在画像中留痕
        cls["routing_error"] = f"{type(e).__name__}: {e}"
    captions = [{"page_number": pg["page_number"], **c} for pg in pages for c in pg["captions"]]
    return {
        "document_id": document_id or (core.doc_id(p.stem.replace("文献", ""))
                                       if p.stem.startswith("文献") else p.stem),
        "source_file": p.name,
        "page_count": page_count,
        "metadata": {k: meta.get(k) for k in ("title", "author", "creationDate") if meta.get(k)},
        "pages": pages,
        "captions": captions,
        "caption_count": {"table": sum(1 for c in captions if c["kind"] == "table"),
                          "figure": sum(1 for c in captions if c["kind"] == "figure")},
        "classification": cls,
    }


def _region_has_content(page, bbox) -> bool:
    """区域内是否有图片对象或矢量绘图（避免把纯正文行当成图）。"""
    from pymupdf import Rect
    r = Rect(*bbox)
    try:
        for info in page.get_image_info():
            if Rect(*info["bbox"]).intersects(r):
                return True
    except Exception:
        pass
    for d in page.get_drawings():
        rect = d.get("rect")
        if rect is not None and rect.intersects(r) and rect.width * rect.height > 400:
            return True
    return False


IN_TEXT_REF = re.compile(
    r"^\s*(图|表|Fig\.?|Figure)\s*\d+(?:\s*[-–—.]\s*\d+)?\s*(为|所示|展示|给出|中|是|表明|显示|可见|可以|可|说明|列出|对比|见|如下)"
)


def _is_two_column_page(page, blocks: list) -> bool:
    """页级双栏判定（与 classify_document 同口径：窄块占多数且左右分布均衡）。

    统计前先丢掉"短块"（≤6 字）：扫描件的坐标轴刻度（"14"）、图内标签（"5"）、
    编号（"1-加热套"）都是窄而短，且在左右两侧均匀分布，会把单栏页判成双栏
    （DOC-002 p35 实测：装置图被误判双栏，横向收敛后切掉左侧编号 1–4）。
    """
    tb = [b for b in blocks if len(b) >= 7 and b[6] == 0 and len(core.norm_ws(b[4])) > 6]
    if len(tb) < 8:
        return False
    narrow = [b for b in tb if (b[2] - b[0]) < page.rect.width * 0.55]
    if len(narrow) < 0.4 * len(tb):
        return False
    mid = page.rect.width * 0.5
    left = sum(1 for b in narrow if (b[0] + b[2]) / 2 < mid)
    right = len(narrow) - left
    return left >= 4 and right >= 4 and min(left, right) / max(left, right) >= 0.4


def _bbox_from_images(page, cap_block, pad: float = 3.0,
                      min_area: float = 1200.0) -> list[float] | None:
    """用**嵌入图像**的真实 bbox 求图区（文字层 PDF 专用）。

    为什么需要：`figure_regions` 的主体是"从图注向上推"，遇到两类版面必错：
      - 图在页顶（DOC-010 p3）：上方没有正文块，上界退到页面顶端，把页眉框进来（实测 y=2）；
      - 图注跨栏居中（DOC-010 p2）：图注块 [189,394,532,415] 横跨两栏，双栏收敛失效，
        横向取到右栏，且左界被推到 180（真实图体从 x=62 开始）。
    嵌入图像自带精确 bbox，直接用它做图区，比任何版面推断都准。

    分配规则：对每张图像，在它**下方**的图注中取"中心 x 最近"的那条
    （同页多图时，左右栏图注的 y 几乎相同，只能靠 x 距离分开）。
    扫描件整页就是一张大图，按面积占比排除，交给原逻辑。
    """
    # 两个接口都要取：`get_image_info()` 只返回"可见放置"，会漏掉拼接图条带中的某几条
    # （DOC-008 p1 的图由 7~8 条横向图像拼成，info 漏了最上面一条 → 图顶被切掉 180 刻度）。
    bbs: list[list[float]] = []
    try:
        for im in page.get_image_info():
            bbs.append(list(im["bbox"]))
    except Exception:
        pass
    try:
        for x in page.get_images(full=True):
            try:
                r = page.get_image_bbox(x)
                bbs.append([r.x0, r.y0, r.x1, r.y1])
            except Exception:
                continue
    except Exception:
        pass
    if not bbs:
        return None
    page_area = page.rect.width * page.rect.height
    imgs = [b for b in bbs
            if (b[2] - b[0]) * (b[3] - b[1]) >= min_area
            and (b[2] - b[0]) * (b[3] - b[1]) <= 0.7 * page_area]
    if not imgs:
        return None
    if max((b[2] - b[0]) * (b[3] - b[1]) for b in imgs) > 0.7 * page_area:
        return None                    # 整页扫描图：图像法无意义
    # 拼接图：先把"上下紧贴"的条带合并成一整块，再判断它离图注多远。
    # 旧实现直接按"离图注 >120pt 丢弃"，会把一张拼接图的上半部分当成"别处的图"
    # （DOC-008 p1：7 条横条拼成一张折线图，顶部那条离图注 125pt 被丢掉 → 180 刻度被切）。
    merged = True
    while merged:
        merged = False
        for i in range(len(imgs)):
            for j in range(len(imgs)):
                if i == j:
                    continue
                a, b = imgs[i], imgs[j]
                overlap = min(a[2], b[2]) - max(a[0], b[0])
                if overlap < 0.5 * min(a[2] - a[0], b[2] - b[0]):
                    continue
                if abs(a[1] - b[3]) <= 2 or abs(b[1] - a[3]) <= 2:      # 上下紧贴
                    imgs[i] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                    imgs.pop(j)
                    merged = True
                    break
            if merged:
                break

    cap_cx = 0.5 * (cap_block[0] + cap_block[2])
    cap_w = max(1.0, cap_block[2] - cap_block[0])
    cands = []
    for bb in imgs:
        if bb[1] >= cap_block[1] + 4:            # 图像在图注下方 → 不是这张图的
            continue
        if cap_block[1] - bb[3] > 120:           # 离图注太远（>120pt）→ 别处的图
            continue
        if cap_block[1] - bb[3] < -15:           # 图像压到图注上 → 也不对
            continue
        cx = 0.5 * (bb[0] + bb[2])
        # 横向归属：图像中心偏离图注中心不超过图注宽度的 0.75 倍。
        # 这个系数按三个实测反例定：DOC-010 p2 的三联图横跨栏缝，最左一张偏 222pt
        # （图注宽 343，0.65 倍）；同一文档 p3 左右两栏各有图、y 同带，邻栏图偏 236pt
        # （图注宽 260，0.91 倍）。0.75 正好把前者收进来、后者排除。
        # 它是经验值，换版式（图注远窄于图体）可能失效，故不用于扫描件。
        if abs(cx - cap_cx) > 0.75 * cap_w:
            continue
        cands.append(bb)
    if not cands:
        return None
    # 按"从图注向上、y 区间接壤"聚成一块（同图的多面板 a/b/c 之间通常只有几个 pt 间隙）
    cands.sort(key=lambda b: -b[3])
    group = []
    for bb in cands:
        if not group:
            group.append(bb)
            continue
        gy0 = min(g[1] for g in group)
        if bb[3] >= gy0 - 25.0:
            group.append(bb)
    bbox = [min(b[0] for b in group) - pad, min(b[1] for b in group) - pad,
            max(b[2] for b in group) + pad, max(b[3] for b in group) + pad]
    return [round(v, 2) for v in core.clamp_bbox(bbox, page.rect)]


def _cut_adjacent_text_column(page, bbox: list[float], blocks: list, min_h_ratio: float = 0.5) -> list[float]:
    """图区右边界若越过"邻栏正文列"，就切到该列左缘。

    起因（DOC-002 p3）：图注块横跨两栏（43→397），二栏页的"按图注收敛"直接把图区拉到 397，
    把右栏参考文献整列框进图里；而真正的图体只到 x≈300。
    判据：候选块必须①起始 x 在图区右侧 40% 之后 ②块高 ≥ 图区高的 55%（成列）
    ③≥100 字符（正文/参考文献行，不是刻度标签）。
    """
    x0, y0, x1, y1 = bbox
    w, hgt = x1 - x0, y1 - y0
    if w < 60 or hgt < 60:
        return bbox
    cands = []
    for b in blocks:
        bx0, by0, bx1, by1 = b[0], b[1], b[2], b[3]
        txt = (b[4] or "").strip()
        if bx0 < x0 + 0.4 * w or bx0 >= x1:
            continue
        if (by1 - by0) < min_h_ratio * hgt:
            continue
        if len(txt) < 100:
            continue
        ov_top = max(by0, y0); ov_bot = min(by1, y1)
        if ov_bot - ov_top < 0.35 * hgt:
            continue
        cands.append(bx0)
    if not cands:
        return bbox
    cut = min(cands) - 4
    if cut - x0 < 60:
        return bbox
    return [x0, y0, cut, y1]


def figure_regions(page, cfg: dict, blocks: list | None = None,
                   min_chars: int | None = None) -> list[dict]:
    """由图注推断图区：图注上方、最近正文块下方之间的区域。

    过滤规则（v0.1）：
      - 排除"图N 为/所示/表明…"这类正文引用（不是图注）；
      - 同一页同一图号只保留位置最靠下的一条（图注在图下方）；
      - 区域必须包含图片对象或较大矢量绘图；
      - 区域高度不超过页面高度的 80%。
    """
    # blocks 可由外部注入：扫描件没有文字层，图注只能来自 OCR 文本（见 figures.parse_document）
    if blocks is None:
        blocks = [b for b in (page.get_text("blocks") or []) if len(b) >= 7 and b[6] == 0]
    else:
        blocks = [b for b in blocks if len(b) >= 7 and b[6] == 0]
    pad = float(cfg.get("engines", {}).get("figure", {}).get("padding_pt", 2.0))
    cands = []
    for b in blocks:
        t = (b[4] or "").strip()
        if not t or len(t) > 400 or IN_TEXT_REF.match(t):
            continue
        hit = core.caption_number(t)
        if not hit or hit[0] != "figure":
            continue
        cands.append((b, hit, t))
    # 同页同图号去重：
    #   - 若同一图号有多个候选且垂直间距 < 60pt，视为"中英双语图注"（如 图3 + Fig.3），取最上面一条；
    #   - 否则说明该号码被正文引用/异位图注重复，取最靠下的一条（图注在图下方）。
    by_num = {}
    for b, hit, t in cands:
        by_num.setdefault(hit[1], []).append((b, hit, t))
    best = {}
    for key, group in by_num.items():
        group.sort(key=lambda x: x[0][1])
        if len(group) > 1 and all(group[i + 1][0][1] - group[i][0][3] < 60 for i in range(len(group) - 1)):
            best[key] = group[0]
        else:
            best[key] = max(group, key=lambda x: x[0][3])
    out = []
    for key, (b, hit, t) in best.items():
        cap_top = b[1]
        # 图区上界：从图注向上扫描"同栏文本块"，遇到密度高的正文块即停。
        # 判据 = 字符数 / 块高 > 1.5 且 ≥40 字；图内 OCR 标签（如 "B = 1.5 Wb/m2"）
        # 密度低，不会被当作上界；这样既避免"图注上方 45% 页高"的粗框，
        # 也避免旧实现要求"半页宽块"在双栏页永远失效的问题。
        col_w = max(1.0, b[2] - b[0])
        top = page.rect.y0
        min_h = 60.0          # 低于此高度不可能是图；遇到"图内 OCR 标签"造成的假上界时要继续往上找
        # 正文块最小字数：中文正文一行约 30–40 字，英文一行约 60–90 字符；
        # 取 25 是为了同时覆盖中文（DOC-002 单行 35 字）与"图内短标签不算正文"（标签普遍 <20）。
        # 正文块最小字数：文字层文档用 40（英文一行 60–90 字符、中文 35+），
        # 但扫描件的 OCR 单行常只有 20–35 字，且"图内标题行"（如 Fig.2 的
        # CONVENTIONAL ORIENTCORE 0.35 mm）字数相近，靠字数无法区分 ——
        # 因此 OCR 场景降到 20 并由调用方显式传入，避免污染文字层路径。
        if min_chars is None:
            min_chars = int(cfg.get("engines", {}).get("figure", {}).get("min_text_chars", 40))
        # 页眉/页脚带：位置即判据，不看字数/密度，也不看横向重叠。
        # 中文页眉普遍很短（"第三章 …" 16 字、密度 1.2），按"密度>1.5 且 ≥25 字"会全部漏掉，
        # 上界于是退到页顶，把页眉框进图区（DOC-002 p22/p35/p50 六处实测）。
        # 页眉块常偏居左/右，与图注栏不重叠，所以这里不做横向过滤，只取"页眉带内最靠下者"。
        margin_top = page.rect.y0 + page.rect.height * 0.08
        heads = [o for o in blocks if o is not b and o[3] <= cap_top + 1 and o[3] <= margin_top]
        if heads:
            top = max(o[3] for o in heads) + 2
        for other in sorted((o for o in blocks if o is not b and o[3] <= cap_top + 1), key=lambda o: -o[3]):
            if min(other[2], b[2]) - max(other[0], b[0]) <= 0.5 * col_w:
                continue
            h = max(1.0, other[3] - other[1])
            dens = len(core.norm_ws(other[4])) / h
            if dens > 1.5 and len(core.norm_ws(other[4])) >= min_chars:
                # 扫描件图区内的轴标签/图例也会形成"密集小块"（如贴在图注上方 5pt），
                # 若据此截断会使图区高度不足；此时跳过它，继续向上找真正的正文块。
                if cap_top - (other[3] + 2) < min_h:
                    continue
                top = max(top, other[3] + 2)
                break
        top = max(top, page.rect.y0)
        top = max(top, cap_top - page.rect.height * 0.8)
        # 横向范围：
        #   - 双栏页必须收敛到图注所在栏（±8pt），否则整幅相框会互相包含（DOC-101 p4）；
        #   - 单栏页**不能**收敛：中文图注常居中且明显窄于图（DOC-002 p35 的装置图，
        #     图注 x=200–410 而图体 x=115–530，按图注宽度裁会切掉编号 1–4 的整条左臂）。
        if _is_two_column_page(page, blocks):
            col_x0 = max(page.rect.x0 + 2, b[0] - 8)
            col_x1 = min(page.rect.x1 - 2, b[2] + 8)
        else:
            # 单栏页：横向取"图区带内所有文本块"的外包（图内编号 1–8、坐标刻度都算），
            # 再与图注取并集；若带内没有块则退回正文区宽度。
            # 直接用整页宽度会把左右页边也带进来（DOC-002 p35 实测 2→593 全宽）。
            band = [o for o in blocks if o is not b and o[3] > top and o[1] < cap_top]
            if band:
                col_x0 = max(page.rect.x0 + 2, min(o[0] for o in band) - 4)
                col_x1 = min(page.rect.x1 - 2, max(o[2] for o in band) + 4)
            else:
                col_x0, col_x1 = page.rect.x0 + 2, page.rect.x1 - 2
            col_x0 = min(col_x0, b[0] - 4)
            col_x1 = max(col_x1, b[2] + 4)
        bbox = core.clamp_bbox([col_x0, top + pad, col_x1, cap_top - pad], page.rect)
        _cut = _cut_adjacent_text_column(page, bbox, blocks)   # 防止把邻栏整列正文框进来
        column_cut = _cut[2] < bbox[2]
        bbox = _cut
        # 文字层 PDF：嵌入图像自带精确 bbox，优先采用（见 _bbox_from_images 的实测反例）
        img_bb = _bbox_from_images(page, b, pad)
        if img_bb and img_bb[3] - img_bb[1] >= 30:
            bbox = img_bb
        if bbox[3] - bbox[1] < 60:
            continue
        if not _region_has_content(page, bbox):
            continue
        out.append({"bbox": [round(v, 2) for v in bbox], "column_cut": column_cut,
                    "caption_bbox": [round(v, 2) for v in b[:4]],
                    "number": hit[1], "text": t[:160]})
    return out
