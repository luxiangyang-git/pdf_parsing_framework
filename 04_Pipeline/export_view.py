# -*- coding: utf-8 -*-
"""交付视图导出：把一次运行的 IR 按"人看得懂"的目录结构摊开。

为什么单独一层：
  `07_Outputs/` 是**证据库**（raw / processed / reports / cache），按机器视角组织，
  适合排查与溯源，但人打开不知道从哪看。本脚本产出的 `08_Deliverables/` 是**阅读层**：
  每篇文献一个文件夹，正文、表格、图、公式、逐页可视化各归其位。

目录结构（每篇）：
  DOC-001/
    00_文档信息.md          篇名/来源/页数/计数/质量分布
    01_正文.txt             按页分段的纯文本
    02_表格/<ID>.csv  + _清单.csv
    03_图片/<ID>.png  + _清单.csv
    04_公式/<ID>.png  + _清单.csv
    05_页面/p001.png …      整页 bbox 叠加图（表=蓝 图=绿 式=橙）

用法：
  python 04_Pipeline/export_view.py                      # 最新一次运行，全部文献
  python 04_Pipeline/export_view.py --run EXT-A --docs 001 002
  python 04_Pipeline/export_view.py --out D:\\导出 --no-pages --dpi 100
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import framework_core as core  # noqa: E402

COLORS = {"table": (0, 90, 200), "figure": (0, 150, 60), "formula": (230, 120, 0)}
KIND_CN = {"table": "表", "figure": "图", "formula": "式"}
TAG = {"table": "TB", "figure": "FG", "formula": "EQ"}
SUBDIR = {"table": "02_表格", "figure": "03_图片", "formula": "04_公式"}


def load_jsonl(p: Path) -> list[dict]:
    if not p.is_file():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def latest_run(raw_root: Path) -> Path | None:
    """raw/ 下带 run.json 的目录里取最新（中断的运行没有 run.json，会被跳过）。"""
    cands = [d for d in raw_root.iterdir() if d.is_dir() and (d / "run.json").is_file()]
    return max(cands, key=lambda d: d.stat().st_mtime) if cands else None


def run_inputs(run: Path) -> dict[str, str]:
    """run.json 里记录的源 PDF 绝对路径 —— 外部语料靠它定位，比按命名猜可靠。"""
    rj = run / "run.json"
    if not rj.is_file():
        return {}
    d = json.loads(rj.read_text(encoding="utf-8"))
    return {i["document_id"]: i.get("path", "") for i in d.get("inputs", []) if i.get("document_id")}


def _abs_image(rec: dict, cfg: dict, run: Path) -> Path | None:
    """图片/公式截图的位置：IR 里的相对路径 → outputs_root 下；找不到再回退到本次 run 目录。"""
    raw = rec.get("image_path")
    cands: list[Path] = []
    if raw:
        p = Path(raw)
        cands.append(p if p.is_absolute() else core.out_root(cfg) / p)
        cands.append(run / p.name)
    kind = "figures" if rec["element_type"] == "figure" else "formulas"
    cands.append(run / kind / rec["document_id"] / Path(raw or f"{rec['element_id']}.png").name)
    for c in cands:
        if c.is_file():
            return c
    return None


def _label(rec: dict) -> str:
    n = rec.get("figure_number") or rec.get("table_number") or rec.get("formula_number")
    cap = (rec.get("caption") or rec.get("table_title") or "").strip()
    cap = " ".join(str(cap).split())[:100]
    if n and cap:
        return f"{n} {cap}"
    return str(n or cap or "")


def write_text(doc: str, recs: list[dict], out: Path, source: str) -> tuple[int, int]:
    """按页分段写正文；页末列出该页的图表公式（不打断正文流）。"""
    texts = [r for r in recs if r["element_type"] == "text"]
    objs: dict[int, list[dict]] = {}
    for r in recs:
        if r["element_type"] in COLORS:
            objs.setdefault(r["page_number"], []).append(r)
    pages = sorted({r["page_number"] for r in texts} | set(objs))
    lines = [f"{doc} 正文（{len(pages)} 页）", f"源文件：{source}",
             f"导出：{datetime.now():%Y-%m-%d %H:%M}", "=" * 78]
    n_chars = 0
    for pg in pages:
        lines.append(f"\n===== 第 {pg} 页 =====")
        page_texts = sorted(texts_of(texts, pg), key=lambda r: (r.get("reading_order") or 1 << 30,
                                                                (r.get("bounding_box") or [0, 0])[1]))
        for r in page_texts:
            body = (r.get("processed_content") or r.get("original_content") or "").strip()
            if not body:
                continue
            lines.append(body)
            n_chars += len(body)
        if objs.get(pg):
            lines.append("\n-- 本页图/表/公式 --")
            for r in sorted(objs[pg], key=lambda x: (x["element_type"], x["element_id"])):
                kind = r["element_type"]
                ext = ".csv" if kind == "table" else ".png"
                lines.append(f"[{KIND_CN[kind]}] {r['element_id']}  {_label(r)}"
                             f"  →  {SUBDIR[kind]}/{r['element_id']}{ext}")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(texts), n_chars


def texts_of(texts: list[dict], pg: int) -> list[dict]:
    return [r for r in texts if r["page_number"] == pg]


def write_tables(recs: list[dict], d: Path) -> int:
    sub = d / SUBDIR["table"]
    sub.mkdir(parents=True, exist_ok=True)
    rows = []
    for r in sorted([x for x in recs if x["element_type"] == "table"],
                    key=lambda x: (x["page_number"], x["element_id"])):
        cells = r.get("cells") or []
        fn = sub / f"{r['element_id']}.csv"
        with open(fn, "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows(cells)
        xl = _write_xlsx(r, sub / f"{r['element_id']}.xlsx")
        rows.append({"编号": r["element_id"], "页": r["page_number"], "行": len(cells),
                     "列": max((len(x) for x in cells), default=0),
                     "质量": r.get("quality_status", ""), "表题": _label(r),
                     "合并单元格": len([s for s in (r.get("cell_spans") or [])
                                    if s.get("rowspan", 1) > 1 or s.get("colspan", 1) > 1]),
                     "文件": fn.name, "xlsx": xl})
    _write_index(sub, rows, ["编号", "页", "行", "列", "质量", "表题", "合并单元格", "文件", "xlsx"])
    return len(rows)


def _write_xlsx(rec: dict, path: Path) -> str:
    """把表格写成真合并的 xlsx：CSV 表达不了 rowspan/colspan，Excel 才能。

    IR 里 `cells` 已是"跨行跨列都填了值"的摊平网格，`cell_spans` 记录谁该合并；
    这里先清空被覆盖的格子，再按 spans 建 merged range，否则 Excel 打开会提示
    "合并后仅保留左上角值"，看起来像丢数据。
    """
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, Side
        from openpyxl.utils import get_column_letter
    except Exception:
        return "缺 openpyxl"
    cells = rec.get("cells") or []
    if not cells:
        return "空表"
    wb = Workbook()
    ws = wb.active
    ws.title = "table"
    ncol = max((len(r) for r in cells), default=0)
    spans = [s for s in (rec.get("cell_spans") or []) if isinstance(s, dict)]
    covered = set()
    for s in spans:
        r0, c0 = int(s.get("row", 0)), int(s.get("col", 0))
        rs, cs = int(s.get("rowspan", 1) or 1), int(s.get("colspan", 1) or 1)
        for rr in range(r0, r0 + rs):
            for cc in range(c0, c0 + cs):
                if (rr, cc) != (r0, c0):
                    covered.add((rr, cc))
    for ri, row in enumerate(cells, 1):
        for ci, v in enumerate(row, 1):
            if (ri - 1, ci - 1) in covered:
                continue
            ws.cell(row=ri, column=ci, value=(v if v not in ("", None) else None))
    thin = Side(style="thin", color="D0D0D0")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for ri in range(1, len(cells) + 1):
        for ci in range(1, ncol + 1):
            c = ws.cell(row=ri, column=ci)
            c.alignment = Alignment(wrap_text=True, vertical="top")
            c.border = border
    for s in spans:
        r0, c0 = int(s.get("row", 0)), int(s.get("col", 0))
        rs, cs = int(s.get("rowspan", 1) or 1), int(s.get("colspan", 1) or 1)
        if rs > 1 or cs > 1:
            ws.merge_cells(start_row=r0 + 1, start_column=c0 + 1,
                           end_row=r0 + rs, end_column=c0 + cs)
    if int(rec.get("header_rows") or 0) > 0:
        for ci in range(1, ncol + 1):
            ws.cell(row=1, column=ci).font = Font(bold=True)
    ws.freeze_panes = "A2"
    for ci in range(1, ncol + 1):
        ws.column_dimensions[get_column_letter(ci)].width = 28
    wb.save(str(path))
    return path.name


def write_images(recs: list[dict], d: Path, cfg: dict, run: Path, kind: str) -> int:
    sub = d / SUBDIR[kind]
    sub.mkdir(parents=True, exist_ok=True)
    rows = []
    for r in sorted([x for x in recs if x["element_type"] == kind],
                    key=lambda x: (x["page_number"], x["element_id"])):
        src = _abs_image(r, cfg, run)
        dst = sub / f"{r['element_id']}.png"
        ok = "-"
        if src:
            shutil.copy2(src, dst)
            ok = "已导出"
        rows.append({"编号": r["element_id"], "页": r["page_number"],
                     "质量": r.get("quality_status", ""),
                     ("图号/题注" if kind == "figure" else "式号"): _label(r),
                     "状态": ok, "文件": dst.name if src else ""})
    key = "图号/题注" if kind == "figure" else "式号"
    _write_index(sub, rows, ["编号", "页", "质量", key, "状态", "文件"])
    return len(rows)


def _write_index(sub: Path, rows: list[dict], fields: list[str]) -> None:
    with open(sub / "_清单.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def write_page_overlays(pdf: Path, recs: list[dict], d: Path, page_count: int, dpi: int) -> int:
    """整页叠加图：只画 IR 入选框，按类型上色，标签用元素序号（避免中文字体问题）。"""
    import pymupdf
    from PIL import Image, ImageDraw

    sub = d / "05_页面"
    sub.mkdir(parents=True, exist_ok=True)
    by_page: dict[int, list[dict]] = {}
    for r in recs:
        if r["element_type"] in COLORS and r.get("bounding_box"):
            by_page.setdefault(r["page_number"], []).append(r)
    k = dpi / 72.0
    doc = pymupdf.open(str(pdf))
    n = min(page_count or doc.page_count, doc.page_count)
    for pg in range(1, n + 1):
        pix = doc[pg - 1].get_pixmap(dpi=dpi)
        im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        dr = ImageDraw.Draw(im)
        for r in by_page.get(pg, []):
            bb = r["bounding_box"]
            c = COLORS[r["element_type"]]
            dr.rectangle([bb[0] * k, bb[1] * k, bb[2] * k, bb[3] * k], outline=c, width=3)
            tags = f"{TAG.get(r['element_type'], '?')} {r['element_id'].split('-')[-1]}"
            tx, ty = bb[0] * k, max(1.0, bb[1] * k - 13)
            dr.rectangle([tx, ty, tx + 8 + 7 * len(tags), ty + 13], fill=(255, 255, 255))
            dr.text((tx + 3, ty + 2), tags, fill=c)
        im.save(sub / f"p{pg:03d}.png")
    doc.close()
    return n


def write_doc_info(doc: str, recs: list[dict], d: Path, source: str, page_count: int) -> dict:
    cnt = Counter(r["element_type"] for r in recs)
    q = Counter(r.get("quality_status") or "?" for r in recs if r["element_type"] != "text")
    worst = max(q, key=lambda x: {"A": 0, "B": 1, "C": 2, "D": 3}.get(x, 0)) if q else "-"
    md = [
        f"# {doc}",
        "",
        f"- 源文件：`{source}`",
        f"- 页数：{page_count}",
        f"- 文本块：{cnt.get('text', 0)}　表格：{cnt.get('table', 0)}　图：{cnt.get('figure', 0)}　公式：{cnt.get('formula', 0)}",
        f"- 图表公式质量分布：{dict(q) or '—'}（最差 {worst}）",
        "",
        "## 怎么看这个文件夹",
        "",
        "| 位置 | 内容 |",
        "|---|---|",
        "| `01_正文.txt` | 按页分段的纯文本，页末列该页的图/表/公式 |",
        "| `02_表格/` | 每张表一个 CSV，`_清单.csv` 是索引 |",
        "| `03_图片/` | 每张图一张 300dpi 截图（原 PDF 裁切） |",
        "| `04_公式/` | 每个公式一张截图 |",
        "| `05_页面/` | 整页叠加图：蓝=表 绿=图 橙=公式，用来核对框得准不准 |",
        "",
        "> 坐标与溯源（run_id / 文件哈希 / bbox）仍在 `07_Outputs/processed/` 的 IR 里，",
        "> 这里只是阅读层，删掉可随时重建。",
    ]
    (d / "00_文档信息.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return {"document_id": doc, "页数": page_count, "文本块": cnt.get("text", 0),
            "表": cnt.get("table", 0), "图": cnt.get("figure", 0), "公式": cnt.get("formula", 0),
            "最差质量": worst}


def export_run(run: Path, cfg: dict, out_root: Path | None = None,
               docs: list[str] | None = None, dpi: int = 110,
               pages: bool = True) -> dict:
    out_root = Path(out_root) if out_root else _deliverable_root(cfg)
    run = Path(run)
    dest = out_root / run.name
    proc = core.out_root(cfg) / "processed"
    pdfs = run_inputs(run)
    doc_dirs = sorted([d for d in run.iterdir() if d.is_dir() and d.name.startswith("DOC-")])
    if docs:
        want = {core.doc_id(x) for x in docs}
        doc_dirs = [d for d in doc_dirs if d.name in want]
    rows = []
    for dd in doc_dirs:
        doc = dd.name
        ir = proc / doc / "ir.jsonl"
        if not ir.is_file():
            print(f"[skip] {doc}: 无 processed/{doc}/ir.jsonl")
            continue
        recs = load_jsonl(ir)
        runs = {r.get("extraction_run_id") for r in recs}
        if runs and runs != {run.name}:
            print(f"[警告] {doc} 的 IR 来自 {sorted(x for x in runs if x)}，与本次 run {run.name} 不一致")
        source = pdfs.get(doc) or "(run.json 未记录)"
        prof = dd / "doc_profile.json"
        page_count = (json.loads(prof.read_text(encoding="utf-8")).get("page_count", 0)
                      if prof.is_file() else 0)
        d = dest / doc
        d.mkdir(parents=True, exist_ok=True)
        write_text(doc, recs, d / "01_正文.txt", source)
        n_t = write_tables(recs, d)
        n_f = write_images(recs, d, cfg, run, "figure")
        n_q = write_images(recs, d, cfg, run, "formula")
        if pages:
            pdf = Path(source) if source and Path(source).is_file() else None
            if pdf is None:
                try:
                    pdf = core.find_pdf(core.resolve(cfg, "original_pdf_dir"), doc.replace("DOC-", ""))
                except FileNotFoundError:
                    pdf = None
            if pdf:
                write_page_overlays(pdf, recs, d, page_count, dpi)
            else:
                print(f"[警告] {doc}: 找不到源 PDF，跳过逐页可视化")
        info = write_doc_info(doc, recs, d, source, page_count)
        info.update({"表": n_t, "图": n_f, "公式": n_q})
        rows.append(info)
        print(f"[ok] {doc}: 正文/表{n_t}/图{n_f}/式{n_q}/页{pages and page_count or 0}")
    _write_overview(dest, rows, run)
    return {"dest": str(dest), "documents": rows}


def _deliverable_root(cfg: dict) -> Path:
    """交付视图根目录：配置 deliverable_dir 相对**框架目录**解析（与 07_Outputs 同级），
    这样即使 --outputs-root 换到别处，阅读层的位置也不会跟着漂。"""
    p = Path((cfg.get("paths", {}) or {}).get("deliverable_dir") or "08_Deliverables")
    return p if p.is_absolute() else (core.FRAMEWORK_ROOT / p)


def _write_overview(dest: Path, rows: list[dict], run: Path) -> None:
    fields = ["document_id", "页数", "文本块", "表", "图", "公式", "最差质量"]
    with open(dest / "_总览.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    md = ["# 解析交付视图", "", f"- 运行：`{run.name}`", f"- 导出：{datetime.now():%Y-%m-%d %H:%M}",
          f"- 文献数：{len(rows)}", "", "| 文献 | 页 | 文本块 | 表 | 图 | 公式 | 最差质量 |",
          "|---|---:|---:|---:|---:|---:|---|"]
    for r in rows:
        md.append(f"| [{r['document_id']}]({r['document_id']}/00_文档信息.md) | {r['页数']} | "
                  f"{r['文本块']} | {r['表']} | {r['图']} | {r['公式']} | {r['最差质量']} |")
    md += ["", "> 机器视角的完整证据（raw/processed/reports/cache）在 `07_Outputs/`，此处仅供阅读与核对。"]
    (dest / "_总览.md").write_text("\n".join(md) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="", help="run_id 或 raw 下的目录路径；空=最新一次成功运行（可跨输出根）")
    ap.add_argument("--docs", nargs="*", default=[], help="只导出这些文献，如 001 002")
    ap.add_argument("--out", default="", help="输出根目录；空=配置 deliverable_dir（默认 08_Deliverables）")
    ap.add_argument("--outputs-root", default="",
                    help="该 run 的输出根（产物在自选目录时用；留空则按注册表自动定位）")
    ap.add_argument("--dpi", type=int, default=110, help="逐页可视化的渲染 dpi")
    ap.add_argument("--no-pages", action="store_true", help="不生成逐页叠加图")
    ap.add_argument("--config", default="")
    a = ap.parse_args()

    cfg = core.load_config(a.config or None)
    cfg["_framework_root"] = str(core.FRAMEWORK_ROOT)
    if a.outputs_root:
        cfg.setdefault("paths", {})["outputs_root"] = str(Path(a.outputs_root).resolve())
    if a.run:
        p = Path(a.run)
        run = p if p.is_dir() else core.run_dir(cfg, a.run)
    else:
        run = core.latest_run(cfg)
    if not run or not Path(run).is_dir():
        raise SystemExit(f"找不到运行目录：{a.run or '（注册表里没有可用运行）'}"
                         f"\n  提示：产物若在自选目录，请加 --outputs-root <该目录>")
    # 从 run 的位置反推输出根：export_run 里的图片相对路径、processed 都以 output_root 为基准
    if not a.outputs_root:
        cfg.setdefault("paths", {})["outputs_root"] = str(Path(run).parent.parent)
    print(f"run    = {run}")
    rep = export_run(run, cfg, Path(a.out) if a.out else None, a.docs or None,
                     dpi=a.dpi, pages=not a.no_pages)
    print(f"\n交付视图 -> {rep['dest']}（{len(rep['documents'])} 篇）")


if __name__ == "__main__":
    main()
