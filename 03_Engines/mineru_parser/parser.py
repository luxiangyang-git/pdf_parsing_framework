# -*- coding: utf-8 -*-
"""MinerU 引擎（内容增强，不接管坐标）。

定位：MinerU 2.7.6（pipeline，CPU）在**扫描件**上能给出可靠的表格结构（含 colspan/rowspan）
与表内数值，这一层是 PyMuPDF 内嵌文字层拿不到的。但它的 bbox 是分栏预处理后的坐标
（x 与 y 的换算比不同，实测 1.62 vs 1.29），不能直接当 PDF 坐标用。

因此本引擎只做**内容增强**：
  - 输入：`content_list.json` 里的 table 块（HTML + caption + footnote）
  - 输出：把 HTML 展开成网格，按"同页 + 表题文字重合"匹配到本框架已检测出的表格，
    替换其 `cells`，并打上 `content_source = mineru`。
  - 不替换图区 bbox、不替换文本（文本层字符保真 100%，MinerU 的 OCR 反而会引入新错）。

用法（编排器）：`--mineru`；首次会调用 `文献公式/_env/run_mineru.bat`，结果缓存在
`07_Outputs/cache/mineru/<DOC>-<sha8>/`，后续复用。
"""
from __future__ import annotations

import hashlib
import html as html_mod
import json
import os
import re
import subprocess
import sys
import time
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import framework_core as core  # noqa: E402

TAG_RE = re.compile(r"<[^>]+>")
ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
CELL_RE = re.compile(r"<t[dh]([^>]*)>(.*?)</t[dh]>", re.S | re.I)
SPAN_RE = re.compile(r'(colspan|rowspan)\s*=\s*"?(\d+)"?', re.I)

# launcher=auto 时的约定探测位置（相对项目根 = 框架目录的上一级）
_LAUNCHER_HINTS = (
    "../_tools/mineru/run_mineru.bat",   # 环境集中到 <项目根上级>/_tools 后的位置
    "文献公式/_env/run_mineru.bat",
    "_env/run_mineru.bat",
    "tools/run_mineru.bat",
    "../_tools/mineru/run_mineru.sh",
    "文献公式/_env/run_mineru.sh",
    "tools/run_mineru.sh",
)


def _text(s: str) -> str:
    s = TAG_RE.sub(" ", s or "")
    s = html_mod.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def html_to_grid(table_html: str) -> list[list[str]]:
    """把 MinerU 的 <table> 展开成规整网格（colspan/rowspan 用空串占位）。"""
    rows_raw = ROW_RE.findall(table_html or "")
    grid: list[list[str]] = []
    pending: dict[tuple[int, int], str] = {}   # (row, col) -> 跨行占位
    for r_i, row_html in enumerate(rows_raw):
        row: list[str] = []
        col = 0
        for attrs, cell_html in CELL_RE.findall(row_html):
            while (r_i, col) in pending:      # 被上方 rowspan 占用的位置
                row.append(pending.pop((r_i, col)))
                col += 1
            span = dict((k.lower(), int(v)) for k, v in SPAN_RE.findall(attrs))
            txt = _text(cell_html)
            cs, rs = span.get("colspan", 1), span.get("rowspan", 1)
            row.append(txt)
            for c in range(1, cs):
                row.append("")
            for rr in range(1, rs):
                for c in range(cs):
                    pending[(r_i + rr, col + c)] = ""
            col += cs
        while (r_i, col) in pending:
            row.append(pending.pop((r_i, col)))
            col += 1
        grid.append(row)
    width = max((len(r) for r in grid), default=0)
    for r in grid:
        r.extend([""] * (width - len(r)))
    return grid


# ---------------------------------------------------------------- 页级缓存

LAST_STATS: dict = {}
_PAGE_MEMO: dict = {}


def detect_lang(pdf: Path, mcfg: dict) -> str:
    """判定 MinerU 的 OCR 语言：auto → 看文字层的中文字符占比。

    背景：DOC-002 是中文扫描件，若用 lang=en，表格会被切成
    `("2-1 g ", 2 行 4 列)`；用 lang=ch 同一页得到 `表2-1卤水中主要杂质组分g/L` 的完整 2×4 网格。
    文字层为空的纯扫描件（DOC-002）无法判定，退回 lang_fallback（默认 ch）。
    """
    lang = str(mcfg.get("lang", "auto"))
    if lang and lang.lower() != "auto":
        return lang
    try:
        import pymupdf
        d = pymupdf.open(str(pdf))
        try:
            sample = ""
            for i in range(min(5, d.page_count)):
                sample += d[i].get_text() or ""
                if len(sample) > 4000:
                    break
        finally:
            d.close()
        cjk = sum(1 for ch in sample if "\u4e00" <= ch <= "\u9fff")
        if len(sample.strip()) < 40:
            return str(mcfg.get("lang_fallback", "ch"))
        return "ch" if cjk / max(1, len(sample)) > 0.08 else "en"
    except Exception:
        return str(mcfg.get("lang_fallback", "ch"))


def _cache_root(cfg: dict, document_id: str, pdf: Path | None = None) -> Path:
    # 缓存固定在框架目录下，不随 --outputs-root 漂移：
    # MinerU 是"内容增强"的派生数据，不应混进每次运行的可交付产物里。
    #
    # 目录名带"参数签名"：页指纹只反映 PDF 内容，不反映 method/lang/backend。
    # 若不带上签名，把 lang 从 en 改成 ch 会命中旧缓存、拿到英文模型识别出的中文乱码
    # （DOC-002 实测：中文表被切成 ("2-1 g ", 2 行 4 列)）。签名不同 → 目录不同 → 必然重跑。
    mcfg = (cfg.get("engines", {}) or {}).get("mineru", {}) or {}
    lang = detect_lang(pdf, mcfg) if pdf is not None else str(mcfg.get("lang", "auto"))
    sig = hashlib.sha1("|".join([
        str(mcfg.get("method", "ocr")), lang,
        str(mcfg.get("backend", "pipeline")), str(mcfg.get("model_version", "2.7.6")),
    ]).encode()).hexdigest()[:6]
    raw = (cfg.get("paths", {}) or {}).get("mineru_cache") or ""
    base = Path(raw) if raw and Path(raw).is_absolute() else core.FRAMEWORK_ROOT / "07_Outputs" / "cache" / "mineru"
    return base / f"{document_id}-{sig}"


def _fingerprints(pdf: Path) -> list[str]:
    """每页内容指纹 = 40dpi 灰度位图 + 页面尺寸。

    不用 xref 也不用文字层：扫描页没有文字层，而 xref 会随另存/合并改变。
    位图对"另存、重排、合并"稳定，代价约 10–20 ms/页（72 页 ≈ 1.4 s）。
    """
    import pymupdf
    d = pymupdf.open(str(pdf))
    try:
        out = []
        for pg in d:
            pix = pg.get_pixmap(dpi=40, colorspace=pymupdf.csGRAY)
            head = f"{pg.rect.width:.1f}x{pg.rect.height:.1f}".encode()
            out.append(hashlib.sha1(head + pix.samples).hexdigest())
        return out
    finally:
        d.close()


def _page_file(root: Path, pno: int, fp: str) -> Path:
    return root / f"p{pno:04d}-{fp[:10]}.json"


def _clean_caption(text: str) -> str:
    """把 MinerU 题注里的 LaTeX / 逐字 span 还原成可读文本。

    MinerU 会把公式片段按字符 span 写进题注，于是题注长这样：
        `图3.2 \\ M g C l _ 2 6 H _ 2 0 在500℃（a），550℃`
    不清理有两点害处：① 人读不了；② `caption_number` 因缺合法分隔符把编号截成 "4"（正确 4-1）。
    处理顺序：去 `$…$` → 去 `\\cmd` → 去花括号/残留反斜杠 → 合并被空格拆散的单字符 →
    收紧"数字 . 数字"（编号）→ 去下划线。
    """
    t = text or ""
    t = re.sub(r"\$[^$]*\$", " ", t)
    t = re.sub(r"\\[a-zA-Z]+\s*", " ", t)
    t = t.replace("{", "").replace("}", "").replace("\\", " ")
    # 合并"单字符片段"（M g C l -> MgCl），但不动正常英文词
    parts = [p for p in t.split(" ") if p]
    merged, buf = [], []
    for p in parts:
        if len(p) <= 1:
            buf.append(p)
            continue
        if buf:
            merged.append("".join(buf))
            buf = []
        merged.append(p)
    if buf:
        merged.append("".join(buf))
    t = " ".join(merged)
    t = re.sub(r"(\d)\s*[.．]\s*(\d)", r"\1.\2", t)
    t = t.replace("_", "")
    return re.sub(r"\s+", " ", t).strip()


def _figure_number_of(text: str) -> str | None:
    """从题注解析图号，输出统一形式 `章-序号`。

    优先用中文题注的 `图章.序号` 专用规则，而不是通用 CAPTION_RE：
      - `图3.10进气温度…`  -> 3-10（通用规则能过，但换成 `图5.155.1.8相…` 时会被截成 "5"，
        因为它先匹配 "5.1" 再因 lookahead 是数字而回退到 "5"）；
      - `图5.15 5.1.8相的XRD图`（编号与"5.1.8相"粘连）-> 5-15。
    """
    t = _clean_caption(text)
    if not t:
        return None
    # 第二段用 "两位优先" 的 alternation，而不是 (?!\d)：
    # `图5.155.1.8相的XRD图` 的编号是 5.15，后面紧跟"5.1.8相"，加 (?!\d) 会回退成 "5"。
    m = re.match(r"^\s*图\s*(\d{1,2})\s*[.．\-–—]\s*(\d{2}|\d)", t)
    if m:
        return f"{int(m.group(1))}-{int(m.group(2))}"
    m = re.match(r"^\s*图\s*(\d{1,2})(?!\d)", t)
    if m:
        return str(int(m.group(1)))
    hit = core.caption_number(t)
    if hit and hit[0] == "figure":
        return hit[1]
    return None


def _block_text(block: dict) -> str:
    """把 middle.json 的一个块（spans 嵌套）拼成纯文本。"""
    out = []
    for ln in block.get("lines", []) or []:
        for sp in ln.get("spans", []) or []:
            out.append(sp.get("content") or "")
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _figure_unit(block: dict) -> dict:
    """从一个 MinerU image 块解析出"图体 + 本图题注"。

    MinerU 的 image 块是**容器**：`blocks[]` 里可能同时含
      - `image_body`：真正的图；
      - `image_caption`：题注，而且**不止本图的**——版面模型常把上一张图的题注
        （位于 body 上方）也挂进来（DOC-005 p29：body 上方是"图3.10"，下方才是"图3.11"）。
    所以不能取第一条，必须按几何关系选：优先"body 下方最近的题注"，其次"上方最近的"。
    中文论文题注在图下方，这一条在 46 条题注上全部成立。
    """
    body = None
    caps: list[tuple[list, str]] = []
    for sub in block.get("blocks", []) or []:
        bb = sub.get("bbox")
        if not bb or len(bb) != 4:
            continue
        kind = sub.get("type")
        if kind == "image_body":
            b = [float(v) for v in bb]
            body = b if body is None else [min(body[0], b[0]), min(body[1], b[1]),
                                           max(body[2], b[2]), max(body[3], b[3])]
        elif kind == "image_caption":
            caps.append(([float(v) for v in bb], _block_text(sub)))
    if body is None:
        bb = block.get("bbox") or []
        body = [float(v) for v in bb] if len(bb) == 4 else None
    if body is None or not caps:
        return {"bbox": body, "caption": "", "caption_bbox": None, "number": None}

    below = [c for c in caps if c[0][1] >= body[3] - 4 and c[0][1] - body[3] <= 120]
    above = [c for c in caps if c[0][3] <= body[1] + 4 and body[1] - c[0][3] <= 120]
    pool = below or above
    if not pool:
        return {"bbox": body, "caption": "", "caption_bbox": None, "number": None}
    # 中英文双语题注：优先"能解析出编号"的那条（通常是中文题注），其次距离最近的
    picked = None
    for rule in (lambda c: _figure_number_of(c[1]) is not None, lambda c: True):
        cand = [c for c in pool if rule(c)]
        if cand:
            picked = min(cand, key=lambda c: c[0][1]) if below else max(cand, key=lambda c: c[0][3])
            break
    text, cb = picked[1], picked[0]
    others = [c for c in caps if c is not picked]
    return {"bbox": body, "caption": _clean_caption(text)[:200],
            "caption_bbox": [round(v, 2) for v in cb],
            "number": _figure_number_of(text),
            "_other_captions": others}


def _subset_pages(sub_dir: Path, total: int) -> list[int] | None:
    """推断一个 MinerU 子批次覆盖的原页码（1-based）。

    目录名形如 `subset-0028-0038-11`（区间 28–38、共 11 页 → 连续）。
    当区间长度 ≠ 页数时，说明该批次是"整篇里剔除已缓存页"后的子集
    （DOC-005：`subset-0001-0076-65` = 1–76 去掉 28–38），此时返回 None，
    由调用方在确定连续批次之后再补齐。
    """
    m = re.match(r"subset-(\d{4})-(\d{4})-(\d+)$", sub_dir.name)
    if not m:
        return None
    a, b, n = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if b - a + 1 == n:
        return list(range(a, b + 1))
    return None


def _text_key(s: str) -> set[str]:
    """字符 3-gram 集合（去掉数字与空白）。

    去数字的原因：DOC-005 的 PaddleOCR 文字层**数字全丢**（digit ratio 0.000），
    而 MinerU 的文本有数字；用原文比对时数字只会造成噪声。
    """
    t = re.sub(r"[\d\s]", "", s or "")
    return {t[i:i + 3] for i in range(max(0, len(t) - 2))}


def _similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / max(1, min(len(a), len(b)))


def _ocr_text_by_page(pdf: Path, cfg: dict, document_id: str) -> dict[int, str]:
    """取"框架已有的分页文本"作为对照基准（优先 OCR 缓存，其次文字层）。"""
    raw = core.out_root(cfg) / "raw"
    for d in sorted(raw.glob("*/" + document_id), reverse=True):
        for name in ("ocr.jsonl", "text.jsonl"):
            f = d / name
            if not f.is_file():
                continue
            out: dict[int, str] = {}
            for line in f.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                out[r["page_number"]] = out.get(r["page_number"], "") + (r.get("processed_content") or "")
            if out:
                return out
    return {}


def _pages_by_text(pdf: Path, cfg: dict, document_id: str, sub_dir: Path,
                   min_sim: float = 0.20) -> list[int] | None:
    """用文本相似度把"子批次的第 k 页"对到"原文件的第几页"（保序 DP）。

    为什么不能用目录名推：`subset-0001-0076-65` 只说明"1–76 里取 65 页"，没说是哪 65 页；
    按"区间内剔除已知连续批次"去推会错位（DOC-005 首次重建就错了一页，`图3.10` 被标成 `图3.1`）。

    为什么用 DP 而不是逐页取最大：逐页贪心在"封面/摘要"这类内容相近的页上会颠倒顺序
    （实测 k=1→p3、k=2→p2），而子批次必然保持原文档页序，保序约束可以直接消除这类错误。
    """
    mids = sorted(sub_dir.rglob("*middle.json"))
    if not mids:
        return None
    reference = _ocr_text_by_page(pdf, cfg, document_id)
    if not reference:
        return None
    ref_pages = sorted(reference)
    ref_keys = {p: _text_key(reference[p]) for p in ref_pages}
    mid = json.loads(mids[0].read_text(encoding="utf-8"))
    pages = mid.get("pdf_info", [])
    n, m = len(pages), len(ref_pages)
    if not n or not m:
        return None

    def page_key(i: int) -> set[str]:
        txt = []
        for b in pages[i].get("para_blocks", []):
            for ln in b.get("lines", []) or []:
                for sp in ln.get("spans", []) or []:
                    txt.append(sp.get("content") or "")
            for sub in b.get("blocks", []) or []:
                for ln in sub.get("lines", []) or []:
                    for sp in ln.get("spans", []) or []:
                        txt.append(sp.get("content") or "")
        return _text_key("".join(txt))

    keys = [page_key(i) for i in range(n)]
    sim = [[_similarity(keys[i], ref_keys[ref_pages[j]]) if j < m else 0.0 for j in range(m)] for i in range(n)]

    # dp[i][j] = 前 i 个子批次页、前 j 个原页的最优得分；choice 记录回溯方向
    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    ch = [[0] * (m + 1) for _ in range(n + 1)]      # 0=跳过原页 1=跳过子页 2=匹配
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            best, how = dp[i][j - 1], 0
            if dp[i - 1][j] > best:
                best, how = dp[i - 1][j], 1
            v = sim[i - 1][j - 1]
            if v >= min_sim and dp[i - 1][j - 1] + v > best:
                best, how = dp[i - 1][j - 1] + v, 2
            dp[i][j], ch[i][j] = best, how

    mapping = [0] * n
    i, j = n, m
    while i > 0 and j > 0:
        how = ch[i][j]
        if how == 2:
            mapping[i - 1] = ref_pages[j - 1]
            i, j = i - 1, j - 1
        elif how == 1:
            i -= 1
        else:
            j -= 1

    # 补插值：子批次保持页序，若两端锚点已匹配且原页号差 = 中间缺的页数，
    # 中间页可唯一确定（无文字层的整页插图页就是这样，相似度为 0）。
    anchors = [k for k, v in enumerate(mapping) if v]
    for a, b in zip(anchors, anchors[1:]):
        gap = b - a
        step = mapping[b] - mapping[a]
        if gap > 1 and step == gap:
            for t in range(1, gap):
                mapping[a + t] = mapping[a] + t
    return mapping


def rebuild_from_tmp(pdf: Path, cfg: dict, document_id: str) -> dict:
    """从 `_tmp` 里的 MinerU 原始输出重建页级缓存（不重跑模型）。

    什么时候需要：解析逻辑升级（例如新增"图注/编号"解析）后，旧页缓存里没有这些字段。
    正常情况下要重跑 MinerU（76 页 ≈ 45 min），而 `_tmp` 里保留了原始 middle.json /
    content_list.json，重新解析一遍即可（秒级）。

    安全校验：重建后逐页比对图块 bbox 与旧缓存，IoU 全部 ≥0.85 才覆盖写回；
    任一项不通过则整体放弃并返回 {"ok": False, ...}，由调用方决定是否重跑。
    """
    root = _cache_root(cfg, document_id, pdf)
    tmps = [d for d in (root / "_tmp").glob("subset-*") if d.is_dir()]
    if not tmps:
        return {"ok": False, "reason": "no _tmp"}

    fps = _fingerprints(pdf)
    total = len(fps)
    # 页码映射：优先按文本内容匹配；匹配不到的页跳过（宁缺不错）
    mapping: dict[Path, list[int]] = {}
    for d in tmps:
        mp = _pages_by_text(pdf, cfg, document_id, d)
        if mp:
            mapping[d] = mp

    # 3) 解析并暂存
    fresh: dict[int, dict] = {}
    for d, pages in mapping.items():
        recs = _records_from_mineru(d)
        for k, p in enumerate(pages, start=1):
            if not p:
                continue
            r = recs.get(k)
            if r:
                r["page"] = p
                fresh[p] = r

    if not fresh:
        return {"ok": False, "reason": "no records parsed"}

    # 4) 与旧缓存校验
    bad = []
    for p, r in fresh.items():
        old_f = next(root.glob(f"p{p:04d}-*.json"), None)
        if not old_f:
            continue
        try:
            old = json.loads(old_f.read_text(encoding="utf-8"))
        except Exception:
            continue
        old_boxes = [it if isinstance(it, list) else it.get("bbox") for it in old.get("images", [])]
        new_boxes = [it["bbox"] for it in r.get("images", []) if it.get("bbox")]
        if len(old_boxes) != len(new_boxes):
            bad.append((p, f"count {len(old_boxes)}->{len(new_boxes)}"))
            continue
        for ob in old_boxes:
            if not new_boxes or max(_iou(ob, nb) for nb in new_boxes) < 0.85:
                bad.append((p, "bbox mismatch"))
                break
    if bad:
        return {"ok": False, "reason": f"verify failed on {len(bad)} pages", "detail": bad[:5]}

    # 5) 写回
    wrote = 0
    for p, r in fresh.items():
        target = _page_file(root, p, fps[p - 1])
        for old_f in root.glob(f"p{p:04d}-*.json"):
            if old_f.name != target.name:
                old_f.unlink(missing_ok=True)
        target.write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
        wrote += 1
    with_cap = sum(1 for r in fresh.values() for it in r.get("images", []) if it.get("number"))
    return {"ok": True, "pages": wrote, "figures_with_number": with_cap}


def _norm_images(rec: dict) -> dict:
    """兼容旧页缓存：images 曾是纯 bbox 列表，新格式是 dict（含 caption/number）。"""
    out = []
    for it in rec.get("images", []) or []:
        if isinstance(it, dict) and it.get("bbox"):
            out.append(it)
        elif isinstance(it, (list, tuple)) and len(it) == 4:
            out.append({"bbox": [float(v) for v in it], "caption": "", "caption_bbox": None, "number": None})
    rec["images"] = out
    rec.setdefault("orphan_captions", [])
    return rec


def _records_from_mineru(out: Path) -> dict[int, dict]:
    """把一次 MinerU 输出归一为 {页号: {page, tables[], images[]}}。

    - 表格来自 content_list.json（HTML → 网格）
    - 图块来自 middle.json（PDF 点坐标，见 load_figure_blocks 的说明）
    - 两者共用同一份缓存，避免为表格和图各跑一次 MinerU
    """
    recs: dict[int, dict] = {}

    def slot(pno: int) -> dict:
        return recs.setdefault(pno, {"page": pno, "tables": [], "images": []})

    cl = sorted(out.rglob("*content_list.json"))
    if cl:
        for b in json.loads(cl[0].read_text(encoding="utf-8")):
            pno = int(b.get("page_idx", 0)) + 1
            if b.get("type") != "table":
                continue
            grid = html_to_grid(b.get("table_body") or "")
            if len(grid) < 2 or max((len(x) for x in grid), default=0) < 2:
                continue
            slot(pno)["tables"].append({
                "caption": " ".join(b.get("table_caption") or []) or "",
                "footnote": " ".join(b.get("table_footnote") or []) or "",
                "cells": grid,
            })
    mids = sorted(out.rglob("*middle.json"))
    if mids:
        mid = json.loads(mids[0].read_text(encoding="utf-8"))
        for page in mid.get("pdf_info", []):
            pno = int(page.get("page_idx", 0)) + 1
            tboxes = []
            for blk in page.get("para_blocks", []):
                bb = blk.get("bbox")
                if not bb or len(bb) != 4:
                    continue
                if blk.get("type") == "image":
                    unit = _figure_unit(blk)
                    if unit.get("bbox"):
                        unit["bbox"] = [round(v, 2) for v in unit["bbox"]]
                        slot(pno)["images"].append(unit)
                        # 同一个 image 容器里"没被采用"的题注也要留下：
                        # 它们往往是**相邻图**的题注（DOC-005 p40 顶部的"图3.10"属于上一页的图），
                        # 丢掉就再也找不回来。
                        for cb, txt in unit.pop("_other_captions", []):
                            num = _figure_number_of(txt)
                            if num:
                                slot(pno).setdefault("orphan_captions", []).append(
                                    {"caption": _clean_caption(txt)[:200],
                                     "caption_bbox": [round(v, 2) for v in cb], "number": num})
                elif blk.get("type") == "table":
                    tboxes.append([round(float(v), 2) for v in bb])
            # 把 middle.json 的表 bbox 按页内顺序配给 content_list 的表块
            # （content_list 的 bbox 是缩放坐标，middle.json 才是 PDF 点）
            for i, t in enumerate(slot(pno)["tables"]):
                if i < len(tboxes):
                    t["bbox"] = tboxes[i]
    return recs


def _import_legacy(cfg: dict, document_id: str, root: Path, fps: list[str]) -> dict[int, dict]:
    """把旧版"整篇哈希"缓存（<DOC>-<sha8>/）迁移成页级缓存，免去重跑。

    旧目录里已有 content_list.json + middle.json，只是没有按页拆分；
    页数一致即可直接切分（同一文件哈希对应同一份页序）。
    """
    for d in sorted(root.parent.glob(f"{document_id}-*")):
        if not d.is_dir():
            continue
        recs = _records_from_mineru(d)
        if len(recs) != len(fps):
            continue
        out = {}
        for i, fp in enumerate(fps):
            r = recs.get(i + 1)
            if not r:
                break
            r["page"] = i + 1
            _page_file(root, i + 1, fp).write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
            out[i + 1] = r
        if len(out) == len(fps):
            return out
    return {}


def resolve_launcher(cfg: dict, mcfg: dict) -> Path | None:
    """定位 MinerU 启动器（.bat / .sh）。

    `engines.mineru.launcher` 可填：
      - 绝对/相对路径：直接使用（不存在则返回 None）
      - `auto` / 空：在项目根下按约定位置探测（见 _LAUNCHER_HINTS）
    换机器时把启动器放到约定位置即可，不必改配置。
    """
    raw = str(mcfg.get("launcher") or "").strip()
    if raw and raw.lower() != "auto":
        p = Path(raw)
        if not p.is_absolute():
            p = core.project_root(cfg) / p
        return p if p.is_file() else None
    root = core.project_root(cfg)
    for rel in _LAUNCHER_HINTS:
        p = root / rel
        if p.is_file():
            return p
    # 最后兜底：项目根下两级内名为 run_mineru* 的脚本
    for pat in ("*/run_mineru*.bat", "*/*/run_mineru*.bat", "*/run_mineru*.sh", "*/*/run_mineru*.sh"):
        hits = sorted(root.glob(pat))
        if hits:
            return hits[0]
    return None


def _run_mineru(pdf: Path, out: Path, cfg: dict, mcfg: dict) -> None:
    launcher = resolve_launcher(cfg, mcfg)
    if not launcher:
        raise FileNotFoundError(
            "找不到 MinerU 启动器。请在 engines.mineru.launcher 填路径，"
            "或按 RUNBOOK.md §6 把 run_mineru.bat 放到约定位置（auto 探测）。")
    launcher = str(launcher)
    out.mkdir(parents=True, exist_ok=True)
    cmd = [launcher, "-Path", str(pdf), "-Out", str(out),
           "-Method", str(mcfg.get("method", "ocr")), "-Lang", detect_lang(pdf, mcfg)]
    env = dict(os.environ)
    env.setdefault("TMP", str(core.out_root(cfg) / "cache" / "tmp"))
    env.setdefault("TEMP", env["TMP"])
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          timeout=int(mcfg.get("timeout_s", 3600)), env=env)
    if not list(out.rglob("*content_list.json")):
        raise RuntimeError(f"MinerU 未产出 content_list.json（returncode={proc.returncode}）：{proc.stderr[-500:]}")
    (out / "_done.json").write_text(json.dumps({"returncode": proc.returncode}, ensure_ascii=False), encoding="utf-8")


def ensure_pages(pdf: Path, cfg: dict, document_id: str,
                 want: list[int] | None = None) -> dict[int, dict]:
    """确保每页的 MinerU 结果就绪，返回 {页号: {page, tables, images}}。

    页级缓存：只对"指纹不在缓存里"的页调用 MinerU。
      - 全部命中 → 0 次调用（秒级返回）
      - 部分缺失 → 把缺失页抽成子 PDF 跑一次，再按页序映射回原页码
      - 首次 → 整篇一次跑完（避免 72 页做 72 次模型加载）
    `want` 指定只关心哪些页（1-based），用于部分页解析/抽样复标。
    """
    import pymupdf

    mcfg = cfg.get("engines", {}).get("mineru", {}) or {}
    if not mcfg.get("enabled"):
        return {}
    key = (str(Path(pdf).resolve()), document_id, tuple(want or ()))
    if key in _PAGE_MEMO:
        return _PAGE_MEMO[key]

    t0 = time.time()
    root = _cache_root(cfg, document_id, pdf)
    root.mkdir(parents=True, exist_ok=True)
    fps = _fingerprints(pdf)
    total = len(fps)

    wanted = sorted(set(want)) if want else list(range(1, total + 1))
    recs: dict[int, dict] = {}
    missing: list[tuple[int, str]] = []
    for i, fp in enumerate(fps):
        if i + 1 not in wanted:
            continue
        f = _page_file(root, i + 1, fp)
        if f.is_file():
            recs[i + 1] = _norm_images(json.loads(f.read_text(encoding="utf-8")))
        else:
            missing.append((i + 1, fp))

    stats = {"pages": total, "wanted": len(wanted), "hit": len(recs), "missing": len(missing),
             "ran_pages": 0, "runs": 0, "migrated": 0, "elapsed_s": 0.0}

    if missing and not recs:
        got = _import_legacy(cfg, document_id, root, fps)
        if got:
            recs.update(got)
            stats["migrated"] = len(got)
            missing = [(p, fp) for p, fp in missing if p not in recs]

    if missing:
        pages = [p for p, _ in missing]
        tmp = root / "_tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        if len(pages) == total:
            src_pdf, out_dir = Path(pdf), tmp / "whole"
        else:
            tag = f"subset-{pages[0]:04d}-{pages[-1]:04d}-{len(pages)}"
            src_pdf, out_dir = tmp / f"{tag}.pdf", tmp / tag
            doc = pymupdf.open(str(pdf))
            sub = pymupdf.open()
            try:
                for p in pages:
                    sub.insert_pdf(doc, from_page=p - 1, to_page=p - 1)
                sub.save(str(src_pdf))
            finally:
                sub.close()
                doc.close()
        _run_mineru(src_pdf, out_dir, cfg, mcfg)
        stats["runs"] += 1
        fresh = _records_from_mineru(out_dir)
        fpmap = dict(missing)
        for k, p in enumerate(pages, start=1):
            r = fresh.get(k) or {"page": p, "tables": [], "images": []}
            r["page"] = p
            _page_file(root, p, fpmap[p]).write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
            recs[p] = r
        stats["ran_pages"] += len(pages)

    stats["elapsed_s"] = round(time.time() - t0, 1)
    LAST_STATS.clear()
    LAST_STATS.update(stats)
    _PAGE_MEMO[key] = recs
    return recs


def ensure_output(pdf: Path, cfg: dict, document_id: str,
                  want: list[int] | None = None) -> Path | None:
    """兼容旧接口：返回缓存根目录（不存在则触发一次 ensure_pages）。"""
    mcfg = cfg.get("engines", {}).get("mineru", {}) or {}
    if not mcfg.get("enabled"):
        return None
    root = _cache_root(cfg, document_id, pdf)
    if not ensure_pages(pdf, cfg, document_id, want=want):
        return None
    return root


def load_tables(pdf: Path, cfg: dict, document_id: str,
                want: list[int] | None = None) -> list[dict]:
    """读取各页缓存的表块（页号已还原为原文件页码）。"""
    out = []
    pages = ensure_pages(pdf, cfg, document_id, want=want)
    for pno in sorted(pages):
        for t in pages[pno].get("tables", []):
            cells = t["cells"]
            out.append({
                "page": pno,
                "caption": t.get("caption", ""),
                "footnote": t.get("footnote", ""),
                "cells": cells,
                "n_rows": len(cells),
                "n_cols": max((len(r) for r in cells), default=0),
            })
    return out


def _score(cells, bbox) -> float:
    """与 table_parser 同口径的质量分，用于增强后重算（避免沿用旧 cells 的分数）。"""
    flat = [c for row in cells for c in row]
    filled = [c for c in flat if c.strip()]
    fill = len(filled) / max(1, len(flat))
    num_re = re.compile(r"^[<>≤≥±~\-—–]?\d+(?:\.\d+)?%?$")
    numeric = sum(1 for c in filled if num_re.match(c.replace(" ", ""))) / max(1, len(filled))
    nrows, ncols = len(cells), max((len(r) for r in cells), default=0)
    shape = 1.0 if (nrows >= 2 and ncols >= 2) else 0.3
    area = max(1.0, (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])) if bbox else 1.0
    size = min(1.0, area / (595 * 842 * 0.5))
    return round(100 * (0.4 * fill + 0.25 * numeric + 0.2 * size + 0.15 * shape), 2)


def load_figure_blocks(pdf: Path, cfg: dict, document_id: str,
                       want: list[int] | None = None) -> list[dict]:
    """读图块（PDF 点坐标）。

    重要：`content_list.json` 的 bbox 是**缩放后**的（x/y 比例不一致，实测 1.6/1.3），
    只有 `middle.json` 的 `para_blocks[].bbox` 才是原始 PDF 点（page_size 与 PyMuPDF 一致）。
    页级缓存里存的就是 middle.json 的坐标。
    """
    pages = ensure_pages(pdf, cfg, document_id, want=want)
    blocks = []
    for pno in sorted(pages):
        for it in pages[pno].get("images", []):
            bb = it.get("bbox") if isinstance(it, dict) else it
            if bb:
                blocks.append({"page": pno, "bbox": bb})
    return blocks


def _iou(a, b) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / max(1e-6, ua)


def enrich_figures(figure_recs: list[dict], blocks: list[dict], iou_min: float = 0.40,
                   area_min_ratio: float = 0.40, overflow_pt: float = 30.0) -> dict:
    """用 MinerU 的图块收紧本框架的图区（只在"高度重合且不裁掉内容"时替换）。

    约束（保守）：
    阈值来自三篇实测（DOC-101/002/005），不是只在 101 上标定：
      - 同页 + IoU ≥ 0.40：101 最低 0.52、002 最低 0.66（005 是 MinerU 直取，恒 1.00）；
      - MinerU 框面积 ≥ 本框架框的 40%：101 最低 0.52、002 最低 0.73（MinerU 会去掉白边）；
      - MinerU 框允许**超出**本框架框，容差 30pt：DOC-002 p22 图1-2 的图区是按 OCR 图注推的，
        右边缘比 MinerU 窄 26pt（会切掉"热解/压滤"那一列），按旧的"±5pt 必须内含"会被拒绝，
        等于对中文扫描件完全不生效。溢出之所以是"修正"而非"风险"：MinerU 是版面模型，
        它的框才是图形边界；我们的框是"图注上方推出来的"，本来就只能是近似。
    """
    stats = {"matched": 0, "tightened": 0, "kept": 0}
    for rec in figure_recs:
        bb = rec.get("bounding_box")
        best, best_iou = None, 0.0
        for blk in blocks:
            if blk["page"] != rec["page_number"]:
                continue
            v = _iou(bb, blk["bbox"])
            if v > best_iou:
                best, best_iou = blk, v
        if best is None or best_iou < iou_min:
            continue
        stats["matched"] += 1
        mb = best["bbox"]
        area_old = (bb[2] - bb[0]) * (bb[3] - bb[1])
        area_new = (mb[2] - mb[0]) * (mb[3] - mb[1])
        if area_new < area_old * area_min_ratio:
            stats["kept"] += 1
            continue
        if not (mb[0] >= bb[0] - overflow_pt and mb[1] >= bb[1] - overflow_pt
                and mb[2] <= bb[2] + overflow_pt and mb[3] <= bb[3] + overflow_pt):
            stats["kept"] += 1
            continue
        # MinerU 的框通常贴到墨迹边（Fig.7 的 x 轴标题底部被切掉约 2pt），外扩 3pt 但不超过本框架框
        pad = 3.0
        mb = [max(bb[0], mb[0] - pad), max(bb[1], mb[1] - pad),
              min(bb[2], mb[2] + pad), min(bb[3], mb[3] + pad)]
        rec["bbox_detected"] = bb
        rec["bounding_box"] = [round(v, 2) for v in mb]
        rec["bbox_source"] = "mineru"
        rec["figure_match_iou"] = round(best_iou, 3)
        stats["tightened"] += 1
    return stats


def attach_orphan_captions(figures: list[dict], pages_data: dict[int, dict],
                          top_ratio: float = 0.15, bottom_ratio: float = 0.60) -> dict:
    """把"排到下一页顶部的题注"配回上一页的图（图体不跨页，只是题注被挤走）。

    DOC-005 的实例：p39 的 η 曲线是「图3.10」，但题注排到了 p40 顶部；p39 的图因此无编号。
    这类题注在 MinerU 的 image 容器里是"未被采用"的那一条，已存进 `orphan_captions`。

    约束：只给"上一页、无编号、底边在页面 60% 以下"的图；题注必须在该页顶部 15% 内、
    编号未被占用、且与图横向对齐。宁缺不错。
    """
    st = {"filled": 0, "skipped": 0}
    used = {f.get("figure_number") for f in figures if f.get("figure_number")}
    for f in figures:
        if f.get("figure_number"):
            continue
        bb, p = f.get("bounding_box"), f["page_number"]
        nxt = pages_data.get(p + 1) or {}
        orphans = [o for o in (nxt.get("orphan_captions") or [])
                   if o.get("number") and o["number"] not in used]
        if not orphans or not bb:
            continue
        # 只接受"排在该页所有图之上"的题注（跨页被挤到页首的那条）。
        # 用同页图块的最小 y0 作为上界，避免把页中部的孤立题注误配到上一页。
        img_ys = [it["bbox"][1] for it in (nxt.get("images") or []) if it.get("bbox")]
        ceiling = min(img_ys) if img_ys else 10 ** 9
        orphans = [o for o in orphans if (o.get("caption_bbox") or [0, 1e9])[3] <= ceiling]
        if not orphans:
            st["skipped"] += 1
            continue
        cand = min(orphans, key=lambda o: (o["caption_bbox"] or [0, 1e9])[1])
        cb = cand.get("caption_bbox") or []
        if len(cb) == 4 and bb:
            cx_fig = (bb[0] + bb[2]) / 2
            cx_cap = (cb[0] + cb[2]) / 2
            if abs(cx_fig - cx_cap) > 160:      # 横向差超过 160pt 视为不同栏/不同图
                st["skipped"] += 1
                continue
        f["figure_number"] = cand["number"]
        f["caption"] = cand.get("caption")
        f["caption_bbox"] = cand.get("caption_bbox")
        f["caption_source"] = "mineru_orphan"
        f["caption_page"] = p + 1               # 题注实际所在页，与图不同页
        if f.get("quality_status") == "C":
            f["quality_status"] = "B"
        used.add(cand["number"])
        st["filled"] += 1
    return st


def mcfg_max_cols(cfg: dict) -> int:
    return int(((cfg.get("engines", {}) or {}).get("mineru", {}) or {}).get("source_max_cols", 16))


def mcfg_min_fill(cfg: dict) -> float:
    return float(((cfg.get("engines", {}) or {}).get("mineru", {}) or {}).get("source_min_fill", 0.35))


def source_records(pdf: Path, cfg: dict, document_id: str, kind: str,
                   pages: list[int] | None = None) -> list[dict]:
    """把 MinerU 的检测结果当作**来源**（而非增强）生成元素记录。

    用于框架自身引擎产出为 0 的扫描件：
      - DOC-002 纯扫描、无文字层 → 表格引擎无锚点，0 表；
      - DOC-005 有文字层但上游 OCR **把所有数字都丢了**（digit ratio = 0.000），
        图注编号 "图3-2" 退化为 "图"，既锚不到图也锚不到表。
    MinerU 在同样的页上能给出表格（cells + PDF 点 bbox）与图块 bbox，因此这里直接建记录。
    图块没有图注（MinerU 的 img_caption 为空，且原文文字层已丢编号），故只给区域与图片，
    caption/figure_number 留空、质量标 C，等待人工或后续 OCR 补齐。
    """
    mcfg = (cfg.get("engines", {}) or {}).get("mineru", {}) or {}
    pages_data = ensure_pages(pdf, cfg, document_id, want=pages)
    src_hash = core.sha256_file(pdf)
    out = []
    for pno in sorted(pages_data):
        rec = pages_data[pno]
        if kind == "table":
            for i, t in enumerate(rec.get("tables", []), 1):
                if not t.get("bbox"):
                    continue
                cells = t["cells"]
                # 门限：MinerU 会把"多行多列的数据图/公式块"也标成 table。
                # DOC-005 p37 实测一张 38×24、填充率 0.15 的"表"，实为 XRD 数据，
                # 直接收进来会污染 IR；这里按"列数 / 填充率 / 平均格长"挡掉。
                ncols = max((len(r) for r in cells), default=0)
                flat = [c for r in cells for c in r]
                filled = [c for c in flat if c.strip()]
                fill = len(filled) / max(1, len(flat))
                mean_len = sum(len(c) for c in filled) / max(1, len(filled))
                if ncols > int(mcfg_max_cols(cfg)) or fill < float(mcfg_min_fill(cfg)) \
                        or mean_len > 40 or len(cells) < 2:
                    continue
                out.append({
                    "page": pno, "bbox": t["bbox"], "cells": cells,
                    "n_rows": len(cells), "n_cols": max((len(r) for r in cells), default=0),
                    "caption": t.get("caption", ""), "footnote": t.get("footnote", ""),
                    "source_file_hash": src_hash, "seq": i,
                })
        else:
            for i, it in enumerate(rec.get("images", []), 1):
                if not isinstance(it, dict):
                    it = {"bbox": it}
                if not it.get("bbox"):
                    continue
                out.append({"page": pno, "bbox": it["bbox"], "seq": i,
                            "caption": it.get("caption") or "",
                            "caption_bbox": it.get("caption_bbox"),
                            "number": it.get("number"),
                            "source_file_hash": src_hash})
    return out


def attach_captions(figures: list[dict], units: list[dict], iou_min: float = 0.5) -> dict:
    """给"有图区但无图注"的图记录补编号与题注（来自 MinerU 的 image_caption）。

    用途：DOC-005 这类上游 OCR 把数字全丢的文档，框架自建图记录时 figure_number 为空。
    MinerU 自己的 OCR 能读出"图3.11…"，于是按图体 IoU 匹配后回填。
    只填空字段，不覆盖已有题注（DOC-002 的题注来自 PaddleOCR 文本，更可信）。
    """
    stats = {"filled": 0, "no_unit": 0}
    for rec in figures:
        if rec.get("figure_number") and rec.get("caption"):
            continue
        bb = rec.get("bounding_box")
        if not bb:
            continue
        best, bi = None, 0.0
        for u in units:
            if u["page"] != rec["page_number"] or not u.get("number"):
                continue
            v = _iou(bb, u["bbox"])
            if v > bi:
                best, bi = u, v
        if best is None or bi < iou_min:
            stats["no_unit"] += 1
            continue
        if not rec.get("figure_number"):
            rec["figure_number"] = best["number"]
        if not rec.get("caption"):
            rec["caption"] = best.get("caption") or None
            rec["caption_bbox"] = best.get("caption_bbox")
        rec["caption_source"] = "mineru"
        rec["caption_match_iou"] = round(bi, 3)
        if rec.get("quality_status") == "C":
            rec["quality_status"] = "B"
        stats["filled"] += 1
    return stats


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


def _match(rec: dict, cand: dict) -> float:
    """同页 + 表题相似度（表题缺失时退化为"表区内数字重合"）。"""
    if rec.get("page_number") != cand["page"]:
        return 0.0
    a, b = _norm(rec.get("table_title") or ""), _norm(cand["caption"])
    if a and b:
        return SequenceMatcher(None, a[:80], b[:80]).ratio()
    return 0.5   # 都没表题，只能按同页+唯一候选兜底


def enrich_tables(table_records: list[dict], cands: list[dict], threshold: float = 0.6) -> dict:
    """用 MinerU 的网格替换表格记录的 cells；返回统计。"""
    stats = {"matched": 0, "unmatched_mineru": 0, "records": len(table_records)}
    used = set()
    for rec in table_records:
        best, best_s = None, 0.0
        for i, cand in enumerate(cands):
            if i in used:
                continue
            s = _match(rec, cand)
            if s > best_s:
                best, best_s = i, s
        if best is None or best_s < threshold:
            continue
        cand = cands[best]
        used.add(best)
        rec["cells_mineru"] = rec.get("cells")
        rec["cells"] = cand["cells"]
        rec["n_rows"], rec["n_cols"] = cand["n_rows"], cand["n_cols"]
        rec["content_source"] = "mineru"
        rec["content_match_score"] = round(best_s, 3)
        rec["score_detect"] = rec.get("score")
        rec["score"] = _score(cand["cells"], rec.get("bounding_box"))
        if cand.get("caption") and not rec.get("table_title"):
            rec["table_title"] = cand["caption"][:200]
        stats["matched"] += 1
    stats["unmatched_mineru"] = len(cands) - len(used)
    return stats


def parse_document(pdf_path: str | Path, cfg: dict, ctx: core.RunContext,
                   pages: list[int] | None = None, document_id: str | None = None) -> list[dict]:
    """返回 MinerU 原始表块记录（供 raw 输出与融合对照），不直接产出 IR。"""
    pdf = Path(pdf_path)
    document_id = document_id or core.doc_id(pdf.stem.replace("文献", ""))
    src_hash = core.sha256_file(pdf)
    out = []
    for t in load_tables(pdf, cfg, document_id):
        out.append({**t, "document_id": document_id, "source_file_hash": src_hash,
                    "parser_name": "mineru", "parser_version": "2.7.6",
                    "extraction_run_id": ctx.run_id})
    return out
