# -*- coding: utf-8 -*-
"""生成"预填待审"的 ground truth + 每页 bbox 叠加图。

为什么是"预填待审"而不是直接标注：
  从零抄录 3 篇的成本约 4 小时；而框架已经把"它认为有什么"写进了 IR。
  把 IR 预填成草稿，人工只需要做三件判断——**多了（误检）、少了（漏检）、列数对不对**，
  成本降到 1 小时量级。

**这不是标准答案本身**。草稿行的 status=draft，人工核对后改成 specific/ood/unclear。
若直接把 draft 当 GT 用，等于框架自己评自己（P=R=1），结论无意义。

用法：
  python 06_Benchmark/make_draft_gt.py --docs DOC-010 DOC-002 DOC-005
  python 06_Benchmark/make_draft_gt.py --docs DOC-010 --raw 07_Outputs/raw/RUN-xxx
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import framework_core as core  # noqa: E402

FIELDS = ["document_id", "page_number", "element_type", "bbox", "content",
          "cells_json", "n_rows", "n_cols", "status", "annotator", "note"]

COLORS = {"table": (0, 90, 200), "figure": (0, 150, 60), "formula": (230, 120, 0)}
DROPPED = (140, 140, 140)


def load_jsonl(p: Path) -> list[dict]:
    if not p.is_file():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def latest_run(raw_root: Path) -> Path | None:
    runs = [d for d in raw_root.glob("RUN-*") if d.is_dir()]
    return max(runs, key=lambda d: d.stat().st_mtime) if runs else None


def brief(rec: dict) -> str:
    """content 列：优先给"编号 + 题注/表题"，便于人一眼认出是哪个对象。"""
    num = rec.get("figure_number") or rec.get("table_number") or rec.get("formula_number")
    cap = rec.get("caption") or rec.get("table_title") or rec.get("latex") or ""
    cap = " ".join(str(cap).split())[:120]
    if num and cap:
        return f"{num} {cap}"
    return str(num or cap or "")


def draft_rows(doc_dir: Path) -> list[dict]:
    rows = []
    for rec in load_jsonl(doc_dir / "ir.jsonl"):
        t = rec.get("element_type")
        if t not in ("table", "figure", "formula"):
            continue
        cells = rec.get("cells") if t == "table" else None
        rows.append({
            "document_id": rec["document_id"],
            "page_number": rec["page_number"],
            "element_type": t,
            "bbox": ",".join(f"{v:.1f}" for v in (rec.get("bounding_box") or [])),
            "content": brief(rec),
            "cells_json": json.dumps(cells, ensure_ascii=False) if cells else "",
            "n_rows": len(cells) if cells else "",
            "n_cols": max((len(r) for r in cells), default="") if cells else "",
            "status": "draft",
            "annotator": "auto",
            "note": "预填草稿：请核对多了/少了/列数",
            "_q": rec.get("quality_status") or "A",
        })
    rows.sort(key=lambda r: (r["document_id"], r["page_number"],
                             {"table": 0, "figure": 1, "formula": 2}[r["element_type"]]))
    return rows


def sample_per_doc(rows: list[dict], per_type: int) -> list[dict]:
    """每篇每类最多留 per_type 个，**优先挑质量分低的**（C→D→B→A）。"""
    if per_type <= 0:
        return rows
    order = {"C": 0, "D": 0, "B": 1, "A": 2}
    out, cnt = [], {}
    for r in sorted(rows, key=lambda x: (order.get(x["_q"], 1), x["document_id"], x["page_number"])):
        k = (r["document_id"], r["element_type"])
        if cnt.get(k, 0) >= per_type:
            continue
        cnt[k] = cnt.get(k, 0) + 1
        out.append(r)
    return out


def sample_by_page(rows: list[dict], per_type: int) -> list[dict]:
    """按**页**抽样：先挑出"最该看"的对象，再把它所在的整页对象全部纳入。

    为什么按页：Precision 的分母是"GT 覆盖页内的预测数"。若只标某页的 3 张图而跳过同页
    另 2 张，那 2 张会被当成误检，P 被系统性低估。按页覆盖后，页内 FP/FN 才可信。
    """
    if per_type <= 0:
        return rows
    seeds = sample_per_doc(rows, per_type)
    pages = {(r["document_id"], r["page_number"]) for r in seeds}
    out = [r for r in rows if (r["document_id"], r["page_number"]) in pages]
    out.sort(key=lambda r: (r["document_id"], r["page_number"],
                            {"table": 0, "figure": 1, "formula": 2}[r["element_type"]]))
    return out


def render_overlay(pdf_path: Path, page_no: int, kept: list[dict], dropped: list[dict],
                   out_path: Path, dpi: int = 120) -> None:
    """页面上叠加框：IR 里入选的实线彩色，raw 里被丢弃的灰色（提示"看到了但没采用"）。"""
    import pymupdf
    from PIL import Image, ImageDraw

    doc = pymupdf.open(str(pdf_path))
    page = doc[page_no - 1]
    k = dpi / 72.0
    pix = page.get_pixmap(dpi=dpi)
    im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    dr = ImageDraw.Draw(im)

    for r in dropped:
        bb = r.get("bounding_box") or r.get("bbox")
        if not bb:
            continue
        dr.rectangle([bb[0] * k, bb[1] * k, bb[2] * k, bb[3] * k], outline=DROPPED, width=1)
        dr.text((bb[0] * k + 2, bb[3] * k - 10), "cand", fill=DROPPED)

    for r in kept:
        bb = r["bounding_box"]
        c = COLORS.get(r["element_type"], (80, 80, 80))
        dr.rectangle([bb[0] * k, bb[1] * k, bb[2] * k, bb[3] * k], outline=c, width=3)
        dr.text((bb[0] * k + 3, bb[1] * k + 2),
                r.get("element_id", "")[-8:], fill=c)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    im.save(out_path)
    doc.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", nargs="+", required=True, help="如 DOC-010 DOC-002 DOC-005")
    ap.add_argument("--run", default="", help="run_id；给了就自动定位它的 raw 与同根 processed（可跨输出根）")
    ap.add_argument("--outputs-root", default="", help="该 run 的输出根（产物在自选目录时用）")
    ap.add_argument("--processed", default="", help="processed 目录；留空=按 run 所属输出根推断")
    ap.add_argument("--raw", default="", help="raw 运行目录；空=取最新一次成功运行")
    ap.add_argument("--pdf-dir", default="", help="原始 PDF 目录；空=按配置 original_pdf_dir")
    ap.add_argument("--out-csv", default="06_Benchmark/ground_truth/annotations_draft.csv")
    ap.add_argument("--out-dir", default="06_Benchmark/ground_truth/review")
    ap.add_argument("--per-type", type=int, default=3,
                    help="每篇每类最多留几个对象（0=全部）；优先挑质量分低的，默认 3")
    ap.add_argument("--config", default="")
    ap.add_argument("--no-images", action="store_true")
    a = ap.parse_args()

    cfg = core.load_config(Path(a.config)) if a.config else core.load_config()
    if a.outputs_root:
        cfg.setdefault("paths", {})["outputs_root"] = str(Path(a.outputs_root).resolve())
    if a.run:
        raw = core.run_dir(cfg, a.run)
        if not raw:
            raise SystemExit(f"找不到 run：{a.run}（若在自选目录，加 --outputs-root）")
    else:
        raw = Path(a.raw) if a.raw else core.latest_run(cfg)
    root = (core.outputs_root_of_run(cfg, Path(raw).name) if raw else None) or core.out_root(cfg)
    proc = Path(a.processed) if a.processed else Path(root) / "processed"
    pdf_dir = Path(a.pdf_dir) if a.pdf_dir else core.resolve(cfg, "original_pdf_dir")
    if not proc.is_dir():
        raise SystemExit(f"processed 目录不存在：{proc}")
    print(f"processed = {proc}")
    print(f"raw       = {raw}")
    print(f"pdf_dir   = {pdf_dir}")

    all_rows = []
    for doc in a.docs:
        doc = doc if doc.startswith("DOC-") else core.doc_id(doc)
        d = proc / doc
        if not d.is_dir():
            print(f"[skip] {doc}: 无 processed/{doc}/ir.jsonl")
            continue
        rows = draft_rows(d)
        full_n = len(rows)
        rows = sample_by_page(rows, a.per_type)
        all_rows += rows
        by_type = {}
        for r in rows:
            by_type[r["element_type"]] = by_type.get(r["element_type"], 0) + 1
        pages = sorted({r["page_number"] for r in rows})
        note = f"（全量 {full_n}，抽样 {len(rows)}）" if len(rows) != full_n else ""
        print(f"[{doc}] {len(rows)} {by_type} pages={pages} {note}")

        if a.no_images or not raw:
            continue
        pdf_path = None
        try:
            pdf_path = core.find_pdf(pdf_dir, doc.replace("DOC-", ""))
        except FileNotFoundError as e:
            print(f"        (找不到 PDF，跳过叠加图：{e})")
            continue
        kept_by_page = {}
        for rec in load_jsonl(d / "ir.jsonl"):
            if rec.get("element_type") in COLORS:
                kept_by_page.setdefault(rec["page_number"], []).append(rec)
        for page_no in pages:
            dropped = []
            rdir = raw / doc
            for name in ("tables.jsonl", "figures.jsonl", "formulas.jsonl"):
                kept_ids = {k["element_id"] for k in kept_by_page.get(page_no, [])}
                for rec in load_jsonl(rdir / name):
                    if rec.get("page_number") == page_no and rec.get("element_id") not in kept_ids:
                        dropped.append(rec)
            out_png = Path(a.out_dir) / f"{doc}_p{page_no:03d}_overlay.png"
            render_overlay(pdf_path, page_no, kept_by_page.get(page_no, []), dropped, out_png)
        print(f"        叠加图 -> {a.out_dir}/{doc}_p*.png")

    out_csv = Path(a.out_csv)
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with open(out_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows([{k: r.get(k, "") for k in FIELDS} for r in all_rows])
    print(f"\n共 {len(all_rows)} 行 -> {out_csv}")
    print("下一步：对照 review/*.png 修改该表（status 改成 specific/unclear），"
          "再另存为 annotations.csv 后跑 evaluation_metrics.py")


if __name__ == "__main__":
    main()
