# -*- coding: utf-8 -*-
"""质量报告：汇总完整性 / 表格 / 图片三项校验，输出 JSON + Markdown。

A/B/C/D 判定遵循 R1A 规范：覆盖率与结构优先，quality_score 仅辅助。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import framework_core as core  # noqa: E402


_RANK = {"A": 0, "B": 1, "C": 2, "D": 3}


def _worst(statuses: list[str]) -> str:
    vals = [s for s in statuses if s in _RANK]
    return max(vals, key=lambda s: _RANK[s]) if vals else "A"


def overall_status(comp: dict, tables: dict, figures: dict) -> str:
    """综合状态 = 结构/内容各项中最差的一档。

    早期实现只看"有没有 D"，于是"结构对、单元格是 OCR 噪声"的表也能拿到综合 A
    （DOC-101 表1 已复现）。现在把表格的**结构状态**与**内容状态**分开，综合取最差。
    """
    statuses = []
    if comp.get("status"):
        statuses.append(comp["status"])
    for tab in tables.get("details", []):
        statuses.append(tab.get("status", "A"))
        statuses.append(tab.get("content_status", "A"))
    for fig in figures.get("details", []):
        statuses.append(fig.get("status", "A"))
    return _worst(statuses)


def build(run_id: str, doc_reports: dict, cfg: dict) -> tuple[dict, str]:
    rows = []
    for doc, rep in sorted(doc_reports.items()):
        comp = rep.get("completeness", {})
        tabs = rep.get("tables", {})
        figs = rep.get("figures", {})
        rows.append({
            "document_id": doc,
            "pages": comp.get("pages"),
            "page_coverage": comp.get("page_coverage"),
            "text_chars": comp.get("text_chars"),
            "tables": tabs.get("tables", 0),
            "tables_status": tabs.get("by_status", {}),
            "tables_content_status": tabs.get("by_content_status", {}),
            "table_row_width_ok": tabs.get("row_width_ok_rate"),
            "figures": figs.get("figures", 0),
            "figures_status": figs.get("by_status", {}),
            "formulas": rep.get("formulas", 0),
            "text_caption_dups": (rep.get("fusion") or {}).get("caption_duplicates", {}).get("flagged", 0),
            "text_blocks_body": (rep.get("fusion") or {}).get("text_blocks_body"),
            "issues": comp.get("issues", []),
            "status": overall_status(comp, tabs, figs),
        })
    summary = {
        "run_id": run_id,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "framework_version": cfg.get("framework", {}).get("version"),
        "documents": rows,
        "totals": {
            "documents": len(rows),
            "pages": sum((r["pages"] or 0) for r in rows),
            "tables": sum(r["tables"] for r in rows),
            "figures": sum(r["figures"] for r in rows),
            "formulas": sum(r["formulas"] for r in rows),
            "status": {s: sum(1 for r in rows if r["status"] == s) for s in "ABCD"},
        },
        "details": doc_reports,
    }
    md = _md(summary)
    return summary, md


def _md(s: dict) -> str:
    L = [f"# 解析质量报告 · {s['run_id']}", "",
         f"- 生成时间：{s['generated_at']}",
         f"- 框架版本：{s['framework_version']}",
         f"- 文档数：{s['totals']['documents']} / 页数：{s['totals']['pages']}",
         "",
         "## 总览", "",
         "| 文献 | 页 | 文本覆盖率 | 字符 | 正文块 | 图注重复 | 表 | 表结构 | 表内容 | 行宽一致率 | 图 | 图状态 | 公式 | 综合 |",
         "|---|---:|---:|---:|---:|---:|---:|---|---|---:|---:|---|---:|---|"]
    for r in s["documents"]:
        L.append(f"| {r['document_id']} | {r['pages']} | {r['page_coverage']:.0%} | {r['text_chars']} | "
                 f"{r.get('text_blocks_body', '-')} | {r.get('text_caption_dups', 0)} | "
                 f"{r['tables']} | {r['tables_status']} | {r.get('tables_content_status', {})} | "
                 f"{r['table_row_width_ok']} | {r['figures']} | "
                 f"{r['figures_status']} | {r['formulas']} | **{r['status']}** |")
    L += ["", "## 问题清单", ""]
    any_issue = False
    for r in s["documents"]:
        for it in r["issues"]:
            any_issue = True
            L.append(f"- `{r['document_id']}` [{it['level']}] {it['code']}：{it['detail']}")
    if not any_issue:
        L.append("- 无")
    L += ["", "> 说明：表格拆成两列——**结构**（行宽、填充、表区、表题）与**内容**（填充率、表头重复、",
          "> 平均单元格长度、数字比）。扫描件即使结构对，单元格文本是 OCR 噪声时内容列会给出 B/C/D。",
          "> 综合 = 各项中最差的一档，因此不再出现“结构 A + 内容 C → 综合 A”。",
          "> 表格“覆盖率”为近似代理（单元格字符 / 表区字符），与 R0 的 qc_coverage 不同口径。", ""]
    return "\n".join(L)


def from_run(run_id: str, cfg: dict) -> tuple[dict, str]:
    """离线汇总：读取 run 目录下已生成的 *_quality.json。"""
    d = core.out_root(cfg) / "raw" / run_id
    reps = {}
    for p in d.glob("DOC-*/quality.json"):
        doc = p.parent.name
        reps[doc] = json.loads(p.read_text(encoding="utf-8"))
    # 融合报告（图注去重统计）在 processed/<DOC>/ir_report.json
    for doc, rep in reps.items():
        irr = core.out_root(cfg) / "processed" / doc / "ir_report.json"
        if irr.is_file():
            rep["fusion"] = json.loads(irr.read_text(encoding="utf-8"))
    return build(run_id, reps, cfg)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="")
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    cfg = core.load_config(a.config or None)
    cfg["_framework_root"] = str(core.FRAMEWORK_ROOT)
    summary, md = from_run(a.run, cfg)
    out = Path(a.out) if a.out else core.out_root(cfg) / "reports" / a.run / "quality.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (out.parent / "quality.md").write_text(md, encoding="utf-8")
    print(f"quality report -> {out.parent}")


if __name__ == "__main__":
    main()
