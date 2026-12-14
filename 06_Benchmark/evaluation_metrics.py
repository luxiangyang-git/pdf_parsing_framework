# -*- coding: utf-8 -*-
"""评测指标：检测级 P/R/F1、文本 CER、表格单元格准确率。

输入：
  --gt   06_Benchmark/ground_truth/annotations.csv（格式见该目录 README）
  --pred 07_Outputs/processed/（含各 DOC 的 ir.jsonl）或单个 ir.jsonl
输出：
  benchmark_result.json（含分文档、分类型、总体指标）

匹配规则（检测级）：
  - 同一 document + page + element_type；
  - bbox IoU ≥ iou_th（默认 0.5）或（表格）表题编号相同，即判为 TP；
  - 每个预测/GT 只能匹配一次（贪心，按 IoU 降序）。
文本 CER：
  - GT 提供 page 级 content（element_type=page）时，与预测该页拼接文本比较；
  - 用 Levenshtein 距离 / GT 长度。
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import framework_core as core  # noqa: E402


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def _num_hit(num, text) -> bool:
    """表号匹配：要求数字两侧不是其它数字（否则 1 会命中 10、12）。"""
    if not num or not text:
        return False
    return re.search(r"(?<!\d)" + re.escape(str(num)) + r"(?!\d)", str(text)) is not None


def _cell_at(cells, ri, ci):
    if ri < len(cells) and ci < len(cells[ri]):
        return str(cells[ri][ci])
    return None


def cer(ref: str, hyp: str) -> float:
    ref, hyp = _norm(ref), _norm(hyp)
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, rc in enumerate(ref, 1):
        cur = [i]
        for j, hc in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rc != hc)))
        prev = cur
    return prev[-1] / len(ref)


def prf(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(f, 4),
            "tp": tp, "fp": fp, "fn": fn}


def load_gt(path: Path) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if not r.get("document_id"):
                continue
            bbox = None
            if r.get("bbox"):
                try:
                    bbox = [float(x) for x in r["bbox"].replace("，", ",").split(",")]
                except ValueError:
                    bbox = None
            r["bbox"] = bbox
            r["page_number"] = int(r["page_number"])
            rows.append(r)
    return rows


def load_pred(path: Path) -> list[dict]:
    if path.is_file():
        return core.read_jsonl(path)
    out = []
    for p in sorted(path.glob("DOC-*/ir.jsonl")):
        out.extend(core.read_jsonl(p))
    return out


EXCLUDED_STATUS = {"unclear", "ood"}
SCORED_STATUS = {"specific", "common"}


def _status(g: dict) -> str:
    return str(g.get("status") or "").strip().lower()


def match(preds: list[dict], gts: list[dict], iou_th: float = 0.5):
    """检测级匹配 + 表格结构与单元格对比。

    **FP 只在 GT 覆盖的页内统计**：GT 是抽样标注（如文本只标 3 页），若把未标注页的
    预测也算误检，Precision 会被稀释成个位数（DOC-005 76 页只标 3 页时实测 P≈3%）。

    **status=unclear/ood 的行不计入 P/R/F1**：这类行是"人看了也拿不准"或"不在评测范围"
    （DOC-005 p21 表2.1：原文 6×10，MinerU 出网格时行列错位）。若照常计入，它会同时
    变成一个 FN（漏检）和一个 FP（误检），把指标无端拉低——那不是"找错了"，是"找对了但读错了"。
    做法：先让可计分行匹配，再用排除行匹配**剩余**预测；被排除行认领的预测记为"豁免"
    （既不算 TP 也不算 FP），`waived_preds` 单独报出来，保证账能对上。
    """
    scope = {(g["document_id"], int(g["page_number"])) for g in gts}
    preds_in = [p for p in preds if (p["document_id"], int(p["page_number"])) in scope]

    scored = [g for g in gts if _status(g) not in EXCLUDED_STATUS]
    excluded = [g for g in gts if _status(g) in EXCLUDED_STATUS]

    tp = fp = fn = 0
    used = set()
    waived = 0
    cells_tp = cells_total = 0
    shape_ok = shape_total = 0

    def _cands(g):
        out = []
        for i, p in enumerate(preds_in):
            if i in used:
                continue
            if p["document_id"] != g["document_id"] or p["page_number"] != int(g["page_number"]):
                continue
            if p["element_type"] != g["element_type"]:
                continue
            iou = core.bbox_iou(p.get("bounding_box"), g["bbox"]) if g.get("bbox") else 0.0
            same_num = (g["element_type"] == "table"
                        and _num_hit(p.get("table_number"), g.get("content")))
            out.append((iou, same_num, i))
        out.sort(key=lambda x: (-x[0], -int(x[1])))
        return out

    # 1) 被排除的行：只"认领"预测，不计分
    for g in excluded:
        hit = next((i for iou, same, i in _cands(g) if iou >= iou_th or same), None)
        if hit is not None:
            used.add(hit)
            waived += 1

    # 2) 可计分的行：正常 TP/FN
    for g in scored:
        cands = _cands(g)
        hit = next((i for iou, same, i in cands if iou >= iou_th or same), None)
        if hit is None:
            fn += 1
            continue
        used.add(hit)
        tp += 1

        if g["element_type"] == "table" and g.get("cells_json"):
            try:
                gt_cells = json.loads(g["cells_json"])
            except Exception:
                gt_cells = []
            if not gt_cells:
                continue
            pred_cells = preds_in[hit].get("cells") or []
            gt_r = len(gt_cells)
            gt_c = max((len(r) for r in gt_cells), default=0)
            pr_r = len(pred_cells)
            pr_c = max((len(r) for r in pred_cells), default=0)
            shape_total += 1
            if (gt_r, gt_c) == (pr_r, pr_c):
                shape_ok += 1
            # 分母取 max(行)×max(列)：列数被压少时，缺的列必须算错，
            # 否则"6 列变 4 列"反而拿到高分（旧实现只比 min，实测掩盖了列切分问题）。
            for ri in range(max(gt_r, pr_r)):
                for ci in range(max(gt_c, pr_c)):
                    gv = _cell_at(gt_cells, ri, ci)
                    pv = _cell_at(pred_cells, ri, ci)
                    cells_total += 1
                    if gv is not None and pv is not None and _norm(gv) == _norm(pv):
                        cells_tp += 1

    fp = len(preds_in) - len(used)
    res = prf(tp, fp, fn)
    res["gt_scope_preds"] = len(preds_in)
    res["preds_out_of_scope"] = len(preds) - len(preds_in)
    res["scored_rows"] = len(scored)
    res["excluded_rows"] = len(excluded)
    res["waived_preds"] = waived
    if cells_total:
        res["cell_accuracy"] = round(cells_tp / cells_total, 4)
        res["cells_compared"] = cells_total
    if shape_total:
        res["table_shape_match"] = round(shape_ok / shape_total, 4)
        res["tables_compared"] = shape_total
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gt", required=True)
    ap.add_argument("--pred", required=True,
                    help="processed 目录 / 单个 ir.jsonl，或 run_id（按输出根注册表自动定位）")
    ap.add_argument("--outputs-root", default="", help="自选输出根（--pred 给目录时可用绝对路径，也可用这个）")
    ap.add_argument("--out", default="06_Benchmark/benchmark_result.json")
    ap.add_argument("--iou", type=float, default=0.5)
    a = ap.parse_args()

    pred_path = Path(a.pred)
    if not pred_path.exists():
        # 不是路径 → 当 run_id 处理，跨输出根定位到它的 processed
        cfg = core.load_config()
        if a.outputs_root:
            cfg.setdefault("paths", {})["outputs_root"] = str(Path(a.outputs_root).resolve())
        root = core.outputs_root_of_run(cfg, a.pred)
        if not root:
            raise SystemExit(f"找不到 --pred：既不是现存路径，也定位不到 run {a.pred}"
                             f"\n  若产物在自选目录，用绝对路径或加 --outputs-root")
        pred_path = Path(root) / "processed"
        print(f"[info] --pred 按 run 解析为：{pred_path}")
    gt = load_gt(Path(a.gt))
    status_cnt = defaultdict(int)
    for g in gt:
        status_cnt[_status(g) or "(空)"] += 1
    draft_n = status_cnt.get("draft", 0)
    excluded_n = sum(status_cnt.get(k, 0) for k in EXCLUDED_STATUS)
    if draft_n:
        print(f"[警告] GT 中有 {draft_n}/{len(gt)} 行 status=draft（未审核的预填草稿）。"
              f"这种结果等于框架自评，只能用来验证脚本通路，不能对外报指标。")
    if excluded_n:
        detail = ", ".join(f"{k}={status_cnt[k]}" for k in sorted(EXCLUDED_STATUS) if status_cnt.get(k))
        print(f"[提示] {excluded_n} 行被排除在 P/R/F1 之外（{detail}）："
              f"这些行不判对错，但会认领对应预测，不计入 FP。")
    if not gt:
        print("GT 为空：标注尚未开始，指标不可计算（这是预期状态）")
        result = {"status": "no_ground_truth", "note": "见 ground_truth/README.md"}
        Path(a.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return
    preds = load_pred(pred_path)
    by_type = defaultdict(lambda: ([], []))
    for g in gt:
        by_type[g["element_type"]][0].append(g)
    for p in preds:
        by_type[p["element_type"]][1].append(p)
    out = {"iou_threshold": a.iou, "by_type": {}, "overall": {},
           "gt_quality": {"rows": len(gt),
                          "by_status": dict(status_cnt),
                          "draft_rows": draft_n,
                          "excluded_rows": excluded_n,
                          "note": ("draft_rows>0 时指标等于框架自评，不可对外；"
                                   "unclear/ood 行不计入 P/R/F1，其对应预测记入 waived_preds")}}
    scope_pages = {(g["document_id"], int(g["page_number"])) for g in gt}
    pred_pages = {(p["document_id"], int(p["page_number"])) for p in preds}
    out["gt_coverage"] = {
        "annotated_pages": len(scope_pages),
        "pages_with_preds": len(pred_pages),
        "note": "FP 只在标注页内统计；未标注页的预测不计入 P/R，避免抽样 GT 把 Precision 稀释",
    }
    for t, (gs, ps) in by_type.items():
        if t == "page":
            continue
        if not gs:                      # 该类型没有标注 → 不输出 0 分误导读者
            continue
        r = match(ps, gs, a.iou)
        if r["scored_rows"] == 0:       # 全被 unclear/ood 排除 → 不产出 0 分
            out.setdefault("skipped_types", {})[t] = f"全部 {r['excluded_rows']} 行被排除，无可计分行"
            continue
        out["by_type"][t] = r
    # 文本 CER：GT 中 element_type=page 的 content 为该页参考文本
    page_gt = [g for g in gt if g["element_type"] == "page"]
    if page_gt:
        cers = []
        for g in page_gt:
            hyp = "".join(p.get("processed_content") or "" for p in preds
                          if p["document_id"] == g["document_id"] and p["page_number"] == g["page_number"]
                          and p["element_type"] == "text")
            cers.append(cer(g["content"], hyp))
        out["text_cer"] = {"n_pages": len(cers), "mean_cer": round(sum(cers) / len(cers), 4)}
    all_tp = sum(v["tp"] for v in out["by_type"].values())
    all_fp = sum(v["fp"] for v in out["by_type"].values())
    all_fn = sum(v["fn"] for v in out["by_type"].values())
    out["overall"] = prf(all_tp, all_fp, all_fn)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
