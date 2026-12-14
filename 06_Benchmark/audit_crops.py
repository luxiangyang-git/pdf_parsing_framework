# -*- coding: utf-8 -*-
"""交付前自检：找出可疑的图/公式裁切与表格质量。

为什么需要：这一轮踩过的错（图框把邻栏正文框进来、遮罩把整张图涂白只剩一条、
公式截错行、公式框到分栏线）都是"看图才发现"，靠人眼检查 100 张图不现实。
本脚本用**客观判据**把可疑对象挑出来，交给人工只看这几条。

用法：
  python 06_Benchmark/audit_crops.py --run DROP-20261213-170200
  python 06_Benchmark/audit_crops.py --run <raw 目录>
退出码：0=无 error；1=存在 error（可用于 CI/批次验收）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import framework_core as core  # noqa: E402


def _text_overlap(page, bbox: list[float], min_chars: int = 100) -> float:
    """与"段落型文字块"的重叠面积 / 图框面积。>0.15 基本可判定框住了正文。

    注意：PyMuPDF 常把**整页两栏正文合并成一个块**（DOC-008 p1：[57,291,488,707] 675 字），
    这种块不能用——它的重叠比例必然很高，会误报。只统计宽度不超过页宽一半的"单栏块"。
    """
    fa = max(1.0, (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]))
    page_w = max(1.0, page.rect.width)
    inter = 0.0
    for b in page.get_text("blocks") or []:
        if len(b) < 5 or len((b[4] or "").strip()) < min_chars:
            continue
        if (b[2] - b[0]) > 0.55 * page_w:      # 跨栏合并块：跳过
            continue
        iw = min(b[2], bbox[2]) - max(b[0], bbox[0])
        ih = min(b[3], bbox[3]) - max(b[1], bbox[1])
        if iw > 0 and ih > 0:
            inter += iw * ih
    return inter / fa


def _ink_bands(png: Path) -> tuple[int, int, int]:
    """返回 (墨迹带数, 宽, 高)；无 numpy 时返回 (-1, w, h)。"""
    try:
        from PIL import Image
        import numpy as np
    except Exception:
        try:
            from PIL import Image
            return -1, *Image.open(png).size
        except Exception:
            return -1, 0, 0
    im = Image.open(png).convert("L")
    a = np.array(im)
    rows = (a < 128).sum(axis=1)
    bands, cur = 0, False
    for c in rows:
        if c > 0 and not cur:
            bands += 1
            cur = True
        elif c == 0:
            cur = False
    return bands, im.size[0], im.size[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, help="run_id 或 raw 运行目录")
    ap.add_argument("--config", default="")
    ap.add_argument("--out", default="", help="报告输出 csv 路径（默认与 run 同级）")
    a = ap.parse_args()

    cfg = core.load_config(a.config or None)
    p = Path(a.run)
    run = p if p.is_dir() else core.run_dir(cfg, a.run)
    if not run:
        raise SystemExit(f"找不到 run：{a.run}")
    run = Path(run)

    inputs = {}
    try:
        meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
        for it in meta.get("inputs", []):
            inputs[it["document_id"]] = it["path"]
    except Exception:
        pass

    rows, errs, warns = [], 0, 0
    for doc_dir in sorted([d for d in run.iterdir() if d.is_dir() and d.name.startswith("DOC-")]):
        doc = doc_dir.name
        pdf = inputs.get(doc)
        page_cache: dict[int, object] = {}
        docobj = None
        if pdf and Path(pdf).is_file():
            try:
                docobj = pymupdf.open(pdf)
            except Exception:
                docobj = None

        for kind, fn in (("figure", "figures.jsonl"), ("formula", "formulas.jsonl"),
                         ("table", "tables.jsonl")):
            f = doc_dir / fn
            if not f.is_file():
                continue
            for line in f.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                eid = rec.get("element_id", "")
                page_no = int(rec.get("page_number") or 0)
                bbox = rec.get("bounding_box") or []
                issues = []
                if kind == "figure":
                    if len(bbox) == 4:
                        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
                        if w < 40 or h < 40:
                            issues.append(f"框过小({w:.0f}x{h:.0f})")
                        if docobj is not None and page_no:
                            pg = page_cache.get(page_no)
                            if pg is None:
                                pg = docobj[page_no - 1]
                                page_cache[page_no] = pg
                            ov = _text_overlap(pg, bbox)
                            if ov > 0.15:
                                issues.append(f"含正文({ov:.0%})")
                    img = core.out_root(cfg) / (rec.get("image_path") or "")
                    if not rec.get("image_path") or not img.is_file():
                        issues.append("图缺失")
                elif kind == "formula":
                    img = core.out_root(cfg) / (rec.get("image_path") or "")
                    if not img.is_file():
                        issues.append("图缺失")
                    else:
                        bands, w, h = _ink_bands(img)
                        if bands > 2:
                            issues.append(f"多行({bands}带)" if bands > 3 else f"疑似分式({bands}带)")
                        if w and w < 40:
                            issues.append(f"过窄({w}px)")
                else:
                    cells = rec.get("cells") or []
                    flat = [c for r in cells for c in r]
                    filled = [c for c in flat if c and str(c).strip()]
                    if flat and len(filled) / len(flat) < 0.5:
                        issues.append(f"填充率低({len(filled) / len(flat):.2f})")

                lvl = ""
                if issues:
                    hard = [i for i in issues if not i.startswith("疑似分式")]
                    lvl = "error" if hard else "warn"
                    errs += 1 if lvl == "error" else 0
                    warns += 1 if lvl == "warn" else 0
                rows.append({"document_id": doc, "element_id": eid, "kind": kind,
                             "page": page_no, "level": lvl, "issues": "; ".join(issues)})
        if docobj is not None:
            docobj.close()

    out = Path(a.out) if a.out else run / "audit_crops.csv"
    with open(out, "w", encoding="utf-8-sig", newline="") as fh:
        import csv
        w = csv.DictWriter(fh, fieldnames=["document_id", "element_id", "kind", "page", "level", "issues"])
        w.writeheader()
        for r in rows:
            if r["level"]:
                w.writerow(r)

    bad = [r for r in rows if r["level"]]
    print(f"run = {run}")
    print(f"检查对象 {len(rows)} 个：error {errs}，warn {warns}")
    for r in bad[:20]:
        print(f"  [{r['level']}] {r['element_id']} {r['kind']}: {r['issues']}")
    if len(bad) > 20:
        print(f"  …… 其余 {len(bad) - 20} 条见 {out.name}")
    print(f"报告 -> {out}")
    return 1 if errs else 0


if __name__ == "__main__":
    raise SystemExit(main())
