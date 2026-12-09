# -*- coding: utf-8 -*-
"""生成"表格校对表"（corrections.csv），并支持把人工修正回填到 IR。

分工：
  - 本模块只**产出待校对清单**与**机器建议值**，不做任何自动改写；
  - 人工在 CSV 的 `corrected` 列填值（留空=沿用 suggested，suggested 为空=待人工判断）；
  - `--apply` 时把 `corrected/suggested` 回填到 `processed/ir.jsonl` 与该表的 CSV，
    并在记录上写 `review_status=corrected`、`correction_count`，原始值留在 `cells_original`。

标红规则（可解释、可复核）：
  H1 header_dup      表头同一行内文字重复
  H2 numeric_mangled 数字被拆开/错序（如 `98 5 .`、`1.21 1.70`）
  H3 empty_filled    本格为空但同列多数有值（合并格或漏字）
  H4 ocr_spelling    表头词不在本文档词表中，且编辑距离≤2 的高频正文词可替换（如 oss→loss）
  H5 ocr_token       表头出现可疑 OCR 形态（连续同字母、大小写混杂）
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import framework_core as core  # noqa: E402

NUM_FRAG = re.compile(r"^[<>≤≥±~\-—–]?\s*\d+(?:[.,]\d+)?\s+\d+(?:[.,]\d+)?\s*\.?$")
UNIT_HINT = re.compile(r"^(%|℃|°C|mm|cm|m|g|kg|s|min|h|Pa|MPa|GPa|Hz|kHz|A|V|W|kW|Ω|ohm|wt%|mol|K)$", re.I)
SUSPECT = re.compile(r"([A-Za-z])\1{2,}")          # Exclllng / Ioss 之外的连续重复
MIXED = re.compile(r"^[A-Za-z]*[a-z][A-Z][A-Za-z]*$")  # 大小写混杂

def build_vocab(texts: list[dict], min_freq: int = 2) -> dict:
    """从正文（文字层）建立词表，用于给表头拼写错误找候选。

    只用"本文档自己的正文"当依据：扫描件的正文同样来自同一 OCR，但它有上下文与重复，
    比表头更可靠；这也是为什么不用外部词典（会引入领域外词）。
    """
    from collections import Counter
    cnt = Counter()
    for t in texts:
        for w in re.findall(r"[A-Za-z]{3,}", t.get("original_content") or ""):
            cnt[w.lower()] += 1
    return {w: c for w, c in cnt.items() if c >= min_freq}


def suggest_word(token: str, vocab: dict) -> tuple[str, str]:
    """返回 (候选词, 依据)。仅当编辑距离 ≤2 且候选词频更高时给建议。"""
    from difflib import SequenceMatcher
    low = token.lower()
    if low in vocab:
        return "", ""
    best, best_score = "", 0.0
    for w, c in vocab.items():
        if abs(len(w) - len(low)) > 2:
            continue
        r = SequenceMatcher(None, low, w).ratio()
        if r >= 0.72 and r > best_score:
            best, best_score = w, r
    if best and best_score >= 0.72:
        return best, f"sim={best_score:.2f},freq={vocab[best]}"
    return "", ""


HEADER_FIELDS = ["document_id", "element_id", "page", "row", "col", "kind",
                 "current", "suggested", "corrected", "reason", "status"]


def _numeric_share(row: list[str]) -> float:
    vals = [c for c in row if c.strip()]
    if not vals:
        return 0.0
    return sum(1 for c in vals if re.fullmatch(r"[-+]?[\d.,]+%?", c)) / len(vals)


def _looks_header(cells: list[list[str]], row: int) -> bool:
    """表头判定：row0 恒为表头；row1 仅当 row0 与 row1 都是"非数字行"时才算了表头。

    早期版本把前两行一律当表头，导致 DOC-105 的数据行（序号 1..8）被误判为表头并报"OCR 可疑"。
    """
    if row == 0:
        return True
    if row == 1 and len(cells) > 2:
        return _numeric_share(cells[0]) < 0.3 and _numeric_share(cells[1]) < 0.3
    return False


def _suggest_numeric(text: str) -> str:
    """把 `98 5 .` / `98 5` 这类碎片合并成 `98.5`（保守：只在两段数字时动手）。"""
    m = re.findall(r"\d+(?:[.,]\d+)?", text or "")
    if len(m) == 2 and ("." in text or "," in text):
        return f"{m[0]}.{m[1]}"
    if len(m) == 1:
        return m[0]
    return ""


def scan_table(rec: dict, vocab: dict | None = None) -> list[dict]:
    cells = rec.get("cells") or []
    if not cells:
        return []
    ncols = max(len(r) for r in cells)
    grid = [list(r) + [""] * (ncols - len(r)) for r in cells]
    col_filled = [sum(1 for r in grid if r[c].strip()) / len(grid) for c in range(ncols)]
    out = []
    for ri, row in enumerate(grid):
        kind = "header" if _looks_header(grid, ri) else "data"
        seen = {}
        for ci, val in enumerate(row):
            v = (val or "").strip()
            reasons, suggest = [], ""
            if kind == "header" and v:
                seen.setdefault(v.lower(), []).append(ci)
            if kind == "header" and NUM_FRAG.match(v):
                reasons.append("H2 numeric_mangled")
                suggest = _suggest_numeric(v)
            elif NUM_FRAG.match(v):
                reasons.append("H2 numeric_mangled")
                suggest = _suggest_numeric(v)
            if not v and kind == "data" and col_filled[ci] >= 0.6:
                reasons.append("H3 empty_filled")
            if kind == "header" and v:
                for tok in re.findall(r"[A-Za-z]{3,}", v):
                    cand, why = suggest_word(tok, vocab or {})
                    if cand:
                        reasons.append(f"H4 ocr_spelling({tok}->{cand})")
                        suggest = (v.replace(tok, cand)).strip()
                        break
                if not reasons and (SUSPECT.search(v) or MIXED.match(v)):
                    reasons.append("H4 ocr_token")
            if reasons:
                out.append({"document_id": rec.get("document_id"), "element_id": rec["element_id"],
                            "page": rec.get("page_number"), "row": ri, "col": ci, "kind": kind,
                            "current": v, "suggested": suggest, "corrected": "",
                            "reason": "; ".join(reasons), "status": "pending"})
        for text, idxs in seen.items():
            if len(idxs) > 1:
                for ci in idxs[1:]:
                    out.append({"document_id": rec.get("document_id"), "element_id": rec["element_id"],
                                "page": rec.get("page_number"), "row": ri, "col": ci, "kind": kind,
                                "current": grid[ri][ci], "suggested": "", "corrected": "",
                                "reason": "H1 header_dup", "status": "pending"})
    return out


def build(ir_path: Path, out_dir: Path, doc: str | None = None) -> dict:
    recs = core.read_jsonl(ir_path)
    if doc:
        recs = [r for r in recs if r.get("document_id") == doc]
    vocab = build_vocab([r for r in recs if r.get("element_type") == "text"])
    rows = []
    for r in recs:
        if r.get("element_type") == "table":
            rows.extend(scan_table(r, vocab))
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "corrections.csv"
    with open(target, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEADER_FIELDS)
        w.writeheader()
        w.writerows(rows)
    auto = sum(1 for r in rows if r["suggested"])
    return {"file": str(target), "rows": len(rows), "auto_suggested": auto,
            "by_reason": _by_reason(rows)}


def _by_reason(rows: list[dict]) -> dict:
    out = {}
    for r in rows:
        for tag in r["reason"].split("; "):
            out[tag] = out.get(tag, 0) + 1
    return out


def apply(ir_path: Path, csv_path: Path, processed_dir: Path) -> dict:
    """把 CSV 里 corrected/suggested 回填到 IR 与表格 CSV。"""
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        fixes = list(csv.DictReader(f))
    recs = core.read_jsonl(ir_path)
    by_id = {r["element_id"]: r for r in recs if r.get("element_type") == "table"}
    applied, touched = 0, set()
    for fx in fixes:
        new = (fx.get("corrected") or "").strip() or (fx.get("suggested") or "").strip()
        if not new:
            continue
        rec = by_id.get(fx["element_id"])
        if not rec:
            continue
        cells = rec.get("cells") or []
        ri, ci = int(fx["row"]), int(fx["col"])
        if ri >= len(cells) or ci >= len(cells[ri]):
            continue
        if "cells_original" not in rec:
            rec["cells_original"] = json.loads(json.dumps(cells))
        if cells[ri][ci].strip() == new:
            continue
        cells[ri][ci] = new
        applied += 1
        touched.add(rec["element_id"])
        rec["review_status"] = "corrected"
        rec["correction_count"] = int(rec.get("correction_count", 0)) + 1
    core.write_jsonl(ir_path, recs)
    for eid in touched:
        rec = by_id[eid]
        path = processed_dir / rec["document_id"] / "tables" / f"{eid}.csv"
        if path.parent.is_dir():
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                csv.writer(f).writerows(rec["cells"])
    return {"applied": applied, "tables_touched": sorted(touched)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ir", default="", help="processed/ir.jsonl")
    ap.add_argument("--out", default="", help="输出目录（默认 processed/）")
    ap.add_argument("--doc", default="", help="只处理某一篇，如 DOC-101")
    ap.add_argument("--apply", default="", help="回填模式：传入填好的 corrections CSV")
    a = ap.parse_args()
    cfg = core.load_config()
    ir = Path(a.ir) if a.ir else core.out_root(cfg) / "processed" / "ir.jsonl"
    out = Path(a.out) if a.out else core.out_root(cfg) / "processed"
    if a.apply:
        print(json.dumps(apply(ir, Path(a.apply), out), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(build(ir, out, a.doc or None), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
