# -*- coding: utf-8 -*-
"""结果融合：原始引擎输出 → 统一 IR（去重、重编号、跨页关联、schema 校验）。

规则：
  - 表格去重：同页 bbox IoU > 0.5 视为同一张表，保留 score 高者；
  - 图/公式：不去重（不同图注/编号各自成立），但重复 bbox 会标记 review_note；
  - 续表：若 table.continuation=True 且上一页存在同编号表 → parent_id 指向它，page_span=[父页, 本页]；
  - 重编号：去重后按页内顺序重新分配 TX/TB/FG/EQ 序号，保证 element_id 唯一。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import framework_core as core  # noqa: E402


def _renumber(records: list[dict]) -> list[dict]:
    counters = defaultdict(int)
    out = []
    for r in sorted(records, key=lambda x: (x["page_number"], x["element_type"], x["element_id"])):
        key = (r["document_id"], r["page_number"], r["element_type"])
        counters[key] += 1
        r2 = dict(r)
        r2["element_id"] = core.element_id(r["document_id"], r["page_number"],
                                           r["element_type"], counters[key])
        out.append(r2)
    return out


def dedupe_tables(records: list[dict]) -> tuple[list[dict], list[str]]:
    notes = []
    kept = []
    for r in records:
        dup = None
        for k in kept:
            if k["page_number"] == r["page_number"] and core.bbox_iou(k.get("bounding_box"), r.get("bounding_box")) > 0.5:
                dup = k
                break
        if dup is None:
            kept.append(r)
        else:
            if float(r.get("score", 0)) > float(dup.get("score", 0)):
                kept[kept.index(dup)] = r
            notes.append(f"table dedupe: page {r['page_number']} IoU>0.5，保留 score 较高者")
    return kept, notes


def link_crosspage(tables: list[dict]) -> list[dict]:
    by_doc = defaultdict(list)
    for t in tables:
        by_doc[t["document_id"]].append(t)
    for doc, items in by_doc.items():
        items.sort(key=lambda x: x["page_number"])
        for t in items:
            t["page_span"] = [t["page_number"], t["page_number"]]
            t["parent_id"] = None
            if not t.get("continuation"):
                continue
            num = str(t.get("table_number") or "")
            for prev in items:
                if prev is t or prev["page_number"] >= t["page_number"]:
                    continue
                if num and str(prev.get("table_number") or "") == num:
                    t["parent_id"] = prev["element_id"]
                    t["page_span"] = [prev["page_number"], t["page_number"]]
                    break
    return tables


def _repeat_bbox_notes(records: list[dict]) -> list[str]:
    notes = []
    groups = defaultdict(list)
    for r in records:
        if r["element_type"] in {"figure", "formula"} and r.get("bounding_box"):
            groups[(r["document_id"], r["page_number"], r["element_type"])].append(r)
    for key, items in groups.items():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                if core.bbox_iou(items[i]["bounding_box"], items[j]["bounding_box"]) > 0.9:
                    items[j]["review_note"] = "bbox 与同页另一对象高度重叠，需人工确认"
                    notes.append(f"{items[j]['element_id']} bbox 重叠")
    return notes


def mark_caption_duplicates(records: list[dict], iou_min: float = 0.5,
                            sim_min: float = 0.75) -> dict:
    """把"同一段文字既是图注又是正文块"的重复标出来（不删数据）。

    背景：扫描件里图注本身是一个文本块，图区又要用它当 caption，于是 IR 中同一段文字
    出现两次（figure.caption + text.original_content），下游按 text 计数会重复。
    处理：给 text 记录打 `role=caption` 与 `duplicate_of=<figure element_id>`，
    统计口径可据此过滤（`role != caption`），原始数据不丢。
    """
    from difflib import SequenceMatcher
    figs = [r for r in records if r.get("element_type") == "figure" and r.get("caption_bbox")]
    texts = [r for r in records if r.get("element_type") == "text"]
    stats = {"figures_with_caption": len(figs), "text_blocks": len(texts), "flagged": 0}
    for t in texts:
        tb, tt = t.get("bounding_box"), core.norm_ws(t.get("original_content") or "")
        if not tb or not tt:
            continue
        best, best_s = None, 0.0
        for f in figs:
            if f.get("page_number") != t.get("page_number"):
                continue
            if core.bbox_iou(tb, f["caption_bbox"]) < iou_min:
                continue
            ct = core.norm_ws(f.get("caption") or "")
            if not ct:
                continue
            s = 1.0 if tt.startswith(ct[:20]) else SequenceMatcher(None, tt[:60], ct[:60]).ratio()
            if s >= sim_min and s > best_s:
                best, best_s = f, s
        if best is not None:
            t["role"] = "caption"
            t["duplicate_of"] = best["element_id"]
            t["caption_similarity"] = round(best_s, 3)
            stats["flagged"] += 1
    return stats


def fuse(document_id: str, texts: list[dict], tables: list[dict], figures: list[dict],
         formulas: list[dict], run_id: str) -> tuple[list[dict], dict]:
    t, n1 = dedupe_tables(tables)
    t = link_crosspage(t)
    allrecs = texts + t + figures + formulas
    n2 = _repeat_bbox_notes(allrecs)
    allrecs = _renumber(allrecs)
    capstat = mark_caption_duplicates(allrecs)
    errs = []
    for r in allrecs:
        e = core.validate_record(r)
        if e:
            r["schema_errors"] = e
            errs.append((r["element_id"], e))
    counts = defaultdict(int)
    for r in allrecs:
        counts[r["element_type"]] += 1
    body_texts = sum(1 for r in allrecs if r["element_type"] == "text" and r.get("role") != "caption")
    report = {"document_id": document_id, "extraction_run_id": run_id,
              "counts": dict(counts), "total": len(allrecs),
              "dedupe_notes": n1, "overlap_notes": n2,
              "caption_duplicates": capstat, "text_blocks_body": body_texts,
              "schema_errors": errs[:50], "schema_error_count": len(errs)}
    return allrecs, report


def _archive_stale_tables(target: Path, recs: list[dict], run_id: str) -> None:
    """把本次"表格"清单之外的旧 CSV 移到 tables/_superseded/<run_id>/。

    原因：processed/<DOC>/tables/*.csv 是跨运行共用的目录，元素重新编号后旧文件不会消失，
    读目录的人无法判断哪份是当前结果（R0/R1A 审计里已出现过据此误判的情况）。
    处理方式：**移动而不是删除**，并写 _manifest.json 记录当前 run 的有效文件。
    """
    tdir = target / "tables"
    if not tdir.is_dir():
        return
    keep = {f"{r['element_id']}.csv" for r in recs if r.get("element_type") == "table"}
    stale = [p for p in tdir.glob("*.csv") if p.name not in keep]
    if stale:
        sup = tdir / "_superseded" / run_id
        sup.mkdir(parents=True, exist_ok=True)
        for p in stale:
            try:
                p.replace(sup / p.name)
            except OSError:
                pass
    (tdir / "_manifest.json").write_text(json.dumps(
        {"run_id": run_id, "tables": sorted(keep)}, ensure_ascii=False, indent=2), encoding="utf-8")


def fuse_run(run_dir: str | Path, out_dir: str | Path | None = None) -> dict:
    """把一次运行的 raw 记录融合为 IR。

    输出：<processed>/<DOC>/ir.jsonl（逐篇）＋ <processed>/ir.jsonl（本次运行合并）
    注意：早期版本在指定 out_dir 时会把所有篇写进同一个 ir.jsonl 并互相覆盖，
    多篇运行只留最后一篇；本版改为逐篇目录 + 合并文件（2026-12-07 修复）。
    """
    run_dir = Path(run_dir)
    root = Path(out_dir) if out_dir else core.FRAMEWORK_ROOT / "07_Outputs" / "processed"
    doc_dirs = [p for p in run_dir.iterdir() if p.is_dir() and p.name.startswith("DOC-")]
    results, merged = [], []
    for d in doc_dirs:
        def load(name):
            return core.read_jsonl(d / name)
        recs, rep = fuse(d.name, load("text.jsonl"), load("tables.jsonl"),
                         load("figures.jsonl"), load("formulas.jsonl"), run_dir.name)
        target = root / d.name
        target.mkdir(parents=True, exist_ok=True)
        n = core.write_jsonl(target / "ir.jsonl", recs)
        rep["written"] = n
        (target / "ir_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        _archive_stale_tables(target, recs, run_dir.name)
        results.append(rep)
        merged.extend(recs)
    if doc_dirs:
        root.mkdir(parents=True, exist_ok=True)
        core.write_jsonl(root / "ir.jsonl", merged)
        summary = {"run_id": run_dir.name, "documents": len(results), "records": len(merged),
                   "by_document": {r["document_id"]: r["counts"] for r in results},
                   "schema_error_count": sum(r.get("schema_error_count", 0) for r in results)}
        (root / "ir_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"run_id": run_dir.name, "documents": results}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, help="raw 运行目录，或 run_id（可跨输出根定位）")
    ap.add_argument("--out", default="", help="processed 输出目录；留空=该 run 所属输出根下的 processed")
    ap.add_argument("--outputs-root", default="", help="该 run 的输出根（自选目录时用）")
    ap.add_argument("--config", default="")
    a = ap.parse_args()

    cfg = core.load_config(a.config or None)
    if a.outputs_root:
        cfg.setdefault("paths", {})["outputs_root"] = str(Path(a.outputs_root).resolve())
    p = Path(a.run)
    run = p if p.is_dir() else core.run_dir(cfg, a.run)
    if not run:
        raise SystemExit(f"找不到运行目录：{a.run}（若在自选目录，加 --outputs-root）")
    out = Path(a.out) if a.out else (core.outputs_root_of_run(cfg, Path(run).name) or core.out_root(cfg)) / "processed"
    rep = fuse_run(run, out)
    print(json.dumps(rep, ensure_ascii=False, indent=2)[:2000])


if __name__ == "__main__":
    main()
