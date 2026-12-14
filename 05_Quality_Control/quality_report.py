# -*- coding: utf-8 -*-
"""质量报告：汇总完整性 / 表格 / 图片校验，输出 JSON + 可执行的 Markdown。

报告要回答三个问题：
  1. 这篇解析得怎么样？（一句话结论）
  2. 为什么是这个等级？（每个维度：实测值 / 门槛 / 等级）
  3. 要我做什么？（逐条：对象、现象、判据、建议动作、对应文件）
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

# 评级口径（与 table_validation / image_validation / completeness_check 的实现一一对应）
RUBRIC = [
    ("完整性", "覆盖率 ≥95%，且无缺页/漏图/漏表告警",
     "有 warn 级缺口（如题注 3 个只提到 2 张）", "有 error 级（全篇无文本）", "—"),
    ("表格·结构", "无异常，且填充率≥80%、数字比≥20%",
     "无异常但填充率<80% 或数字比<20%；或有轻微异常但填充率仍≥50%",
     "行宽不一致，或填充率<50%", "表格文件缺失/无法读取"),
    ("表格·内容", "填充率≥90%、表头不重复、平均格长≤18、数字比≥20%",
     "填充率≥70% 且平均格长≤24", "填充率≥50%", "填充率<50%（多半是 OCR 噪声）"),
    ("图", "无异常",
     "—（当前不打 B，避免「看着还行」掩盖问题）",
     "1 项异常", "≥2 项异常"),
]

_FIG_ISSUE = {
    "图片文件缺失": "裁图没落盘：确认 raw/figures 下是否有该文件，必要时重跑该篇",
    "近空白": "框内几乎没有墨迹：该图可能只框到空白/页边，核对 05_页面 里图的实际位置",
    "细长条": "宽高比>12：图区很可能只切到一条边，需检查图区推断（图注是否配错）",
    "无 bbox": "记录缺 bbox：IR 不完整，重跑该篇",
}

_TABLE_ACTION = {
    "行宽不一致": "各行单元格数不同：多半是跨栏/并表被切开，打开 xlsx 对照 05_页面 手工核对",
    "行数<2": "只识别到 1 行：可能是表头误判，检查该表 region 或换 --mineru 作来源",
    "填充率低": "大片空格：扫描件请用 --ocr/--mineru 重跑；否则核对是否有合并单元格被摊平",
    "表区过大(疑整页)": "表区覆盖整页：可能把版面当成表格，检查 table 参数或 exclude",
    "无表题": "缺表题：在 02_表格 里补 caption，或确认该表确实无题（无题表易与正文混）",
}


def _worst(statuses: list[str]) -> str:
    vals = [s for s in statuses if s in _RANK]
    return max(vals, key=lambda s: _RANK[s]) if vals else "A"


def overall_status(comp: dict, tables: dict, figures: dict) -> str:
    """综合 = 各维度最差的一档（结构/内容分开计入，避免"结构 A + 内容 C 却报 A"）。"""
    statuses = []
    if comp.get("status"):
        statuses.append(comp["status"])
    for tab in tables.get("details", []):
        statuses.append(tab.get("status", "A"))
        statuses.append(tab.get("content_status", "A"))
    for fig in figures.get("details", []):
        statuses.append(fig.get("status", "A"))
    return _worst(statuses)


def _sample_cells(doc: str, tabs: dict, k: int = 2) -> list[dict]:
    """为每张"内容 B/C/D"的表挑 k 个格子做人工抽检。

    用 element_id 的哈希做确定性抽样：同一张表每次挑到同一批格子，
    换人/换天复核结果可比，而不是每次随机不同。
    """
    import hashlib
    out = []
    for t in tabs.get("details") or []:
        if t.get("content_status") not in ("B", "C", "D"):
            continue
        cells = t.get("_cells") or []
        picked = []
        for idx in range(len(cells)):
            r, c, v = cells[idx]
            if not str(v).strip():
                continue
            h = int(hashlib.md5(f"{t['element_id']}-{r}-{c}".encode()).hexdigest(), 16)
            picked.append((h, r, c, str(v)))
        picked.sort()
        for h, r, c, v in picked[:k]:
            out.append({"element_id": t["element_id"], "page": t.get("page"),
                        "row": r + 1, "col": c + 1,
                        "value": v[:60] + ("…" if len(v) > 60 else ""),
                        "file": f"{doc}/05_页面/p{t.get('page', 1):03d}.png"})
    return out


def _table_actions(t: dict) -> list[dict]:
    acts = []
    for iss in t.get("issues") or []:
        key = iss.split("(")[0]
        acts.append({"element_id": t["element_id"], "kind": "table", "level": t.get("status", "C"),
                     "issue": iss, "why": t.get("_why", ""),
                     "action": _TABLE_ACTION.get(key, "对照 05_页面 核对表格结构"),
                     "file": f"02_表格/{t['element_id']}.xlsx"})
    if t.get("status") == "B":
        gaps = []
        if (t.get("fill_ratio") or 0) < 0.8:
            gaps.append(f"填充率 {t.get('fill_ratio')} < A 要求的 80%")
        if (t.get("numeric_ratio") or 0) < 0.2:
            gaps.append(f"数字比 {t.get('numeric_ratio')} < A 要求的 20%")
        acts.append({"element_id": t["element_id"], "kind": "table", "level": "info",
                     "issue": "结构 B（不是错误）", "why": "；".join(gaps) or "有轻微异常",
                     "action": "无需处理；若该表本就以文字为主，B 是正常结果",
                     "file": f"02_表格/{t['element_id']}.xlsx"})
    if t.get("content_status") == "B":
        gaps = []
        if (t.get("fill_ratio") or 0) < 0.9:
            gaps.append(f"填充率 {t.get('fill_ratio')} < A 要求的 90%")
        if (t.get("mean_cell_len") or 0) > 18:
            gaps.append(f"平均格长 {t.get('mean_cell_len')} > A 要求的 18")
        if (t.get("numeric_ratio") or 0) < 0.2:
            gaps.append(f"数字比 {t.get('numeric_ratio')} < A 要求的 20%")
        if t.get("header_dup"):
            gaps.append(f"表头重复 {t.get('header_dup')} 处")
        acts.append({"element_id": t["element_id"], "kind": "table", "level": "info",
                     "issue": "内容 B（不是错误）", "why": "；".join(gaps) or "略低于 A",
                     "action": "抽样核对 2–3 个单元格即可；不影响可用性",
                     "file": f"02_表格/{t['element_id']}.xlsx"})
    if t.get("content_status") in ("C", "D"):
        acts.append({"element_id": t["element_id"], "kind": "table",
                     "level": t.get("content_status"),
                     "issue": f"内容等级 {t.get('content_status')}：填充 {t.get('fill_ratio')}、"
                              f"平均格长 {t.get('mean_cell_len')}、数字比 {t.get('numeric_ratio')}",
                     "why": "单元格文本偏长/偏空，通常是扫描件 OCR 噪声或合并单元格被摊平",
                     "action": "打开 xlsx 对照 05_页面 抽查 2–3 格；扫描件建议 --ocr 或 --mineru 重跑",
                     "file": f"02_表格/{t['element_id']}.xlsx"})
    return acts


def _figure_actions(f: dict) -> list[dict]:
    acts = []
    for iss in f.get("issues") or []:
        key = iss.split(" ")[0]
        acts.append({"element_id": f["element_id"], "kind": "figure", "level": f.get("status", "C"),
                     "issue": iss,
                     "why": f"尺寸 {f.get('w')}x{f.get('h')}、墨迹比 {f.get('ink_ratio')}",
                     "action": _FIG_ISSUE.get(key, "对照 05_页面 核对图区"),
                     "file": f"03_图片/{f['element_id']}.png"})
    return acts


def _comp_actions(doc: str, issues: list[dict]) -> list[dict]:
    m = {
        "NO_TEXT": ("全篇无文本", "扫描件：用 --ocr 重跑，或确认 PDF 是否损坏"),
        "PAGE_TEXT_MISSING": ("部分页无文本", "这些页可能是插页/纯图页；若是扫描页请开 --ocr"),
        "TABLE_CAPTION_GAP": ("表注多于提取表", "有表没提出来：对照 05_页面 找该表"),
        "FIGURE_CAPTION_GAP": ("图注多于提取图", "有图没提出来：对照 05_页面 找该图"),
        "TABLE_OVERCOUNT": ("提取表多于表注", "可能把版面误当表：核对多出来的表"),
    }
    out = []
    for it in issues:
        code = it.get("code", "")
        name, act = m.get(code, (code, "见 detail"))
        out.append({"element_id": doc, "kind": "document",
                    "level": it.get("level", "warn"),
                    "issue": f"{name}：{it.get('detail', '')}", "why": "", "action": act,
                    "file": f"{doc}/00_文档信息.md"})
    return out


def _verdict(row: dict, actions: list[dict]) -> str:
    hard = len([a for a in actions if a["level"] in ("D", "error")])
    need = len([a for a in actions if a["level"] in ("C", "warn")])
    info = len([a for a in actions if a["level"] in ("info", "B")])
    if row["status"] == "A" and not actions:
        return "可直接使用，未发现问题"
    if hard:
        return f"需修：{hard} 处影响可用性" + (f"，另有 {need} 处待复核" if need else "")
    if need:
        return f"可用，需复核 {need} 处"
    if info:
        return f"可用，{info} 条说明（评为 B 的原因）"
    return "可用，无待处理项"


def build(run_id: str, doc_reports: dict, cfg: dict) -> tuple[dict, str]:
    rows = []
    for doc, rep in sorted(doc_reports.items()):
        comp = rep.get("completeness", {})
        tabs = rep.get("tables", {})
        figs = rep.get("figures", {})
        actions = []
        actions += _comp_actions(doc, comp.get("issues", []) or [])
        ir_tables = {}
        try:
            for rec in core.read_jsonl(core.out_root(cfg) / "processed" / doc / "ir.jsonl"):
                if rec.get("element_type") == "table":
                    ir_tables[rec["element_id"]] = rec.get("cells") or []
        except Exception:
            ir_tables = {}
        for t in tabs.get("details", []):
            t["_cells"] = [[r, c, (row[c] if c < len(row) else "")]
                           for r, row in enumerate(ir_tables.get(t["element_id"], []))
                           for c in range(len(row))]
            actions += _table_actions(t)
        for f in figs.get("details", []):
            actions += _figure_actions(f)
        status = overall_status(comp, tabs, figs)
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
            "status": status,
            "actions": actions,
            "verdict": _verdict({"status": status}, actions),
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
            "actions": sum(len(r["actions"]) for r in rows),
            "actions_need": sum(len([a for a in r["actions"] if a["level"] in ("C", "D", "error", "warn")])
                                for r in rows),
            "actions_info": sum(len([a for a in r["actions"] if a["level"] in ("info", "B")]) for r in rows),
            "status": {s: sum(1 for r in rows if r["status"] == s) for s in "ABCD"},
        },
        "details": doc_reports,
    }
    md = _md(summary)
    return summary, md


def _md(s: dict) -> str:
    t = s["totals"]
    st = t["status"]
    L = [f"# 解析质量报告 · {s['run_id']}", ""]
    L.append(f"> **一句话**：{t['documents']} 篇 / {t['pages']} 页，"
             f"A {st['A']} · B {st['B']} · C {st['C']} · D {st['D']}；"
             f"需复核 **{t.get('actions_need', 0)}** 条、说明性提示 {t.get('actions_info', 0)} 条，逐条列在第三节。")
    L += ["",
          f"- 生成时间：{s['generated_at']}　框架版本：{s['framework_version']}",
          f"- 规模：表 {t['tables']} 张、图 {t['figures']} 张、公式 {t['formulas']} 条",
          "",
          "## 一、总览", "",
          "| 文献 | 页 | 文本覆盖率 | 表（结构/内容） | 图 | 式 | 综合 | 结论 |",
          "|---|---:|---:|---|---:|---:|---|---|"]
    for r in s["documents"]:
        ts = "/".join(f"{k}{v}" for k, v in sorted((r["tables_status"] or {}).items())) or "—"
        tc = "/".join(f"{k}{v}" for k, v in sorted((r["tables_content_status"] or {}).items())) or "—"
        fs = "/".join(f"{k}{v}" for k, v in sorted((r["figures_status"] or {}).items())) or "—"
        L.append(f"| {r['document_id']} | {r['pages']} | {r['page_coverage']:.0%} | "
                 f"{r['tables']}（结构 {ts} / 内容 {tc}） | {r['figures']}（{fs}） | {r['formulas']} | "
                 f"**{r['status']}** | {r['verdict']} |")

    L += ["", "## 二、A/B/C/D 是怎么判的", "",
          "每个对象都按「维度 → 实测值 → 门槛」逐项比对，**取最差的一档**作综合等级。",
          "", "| 维度 | A | B | C | D |", "|---|---|---|---|---|"]
    for name, a, b, c, d in RUBRIC:
        L.append(f"| {name} | {a} | {b} | {c} | {d} |")

    L += ["", "## 三、逐篇明细", ""]
    for r in s["documents"]:
        rep = (s.get("details") or {}).get(r["document_id"], {})
        comp = rep.get("completeness", {}) or {}
        tabs = rep.get("tables", {}) or {}
        figs = rep.get("figures", {}) or {}
        L.append(f"### {r['document_id']} · 综合 **{r['status']}**")
        L.append("")
        L.append(f"**结论**：{r['verdict']}。{r['pages']} 页、文本 {comp.get('text_chars', '-')} 字、"
                 f"覆盖率 {r['page_coverage']:.0%}；表 {r['tables']} 张、图 {r['figures']} 张、"
                 f"式 {r['formulas']} 条。")
        L += ["", "| 维度 | 实测 | 判定门槛 | 等级 |", "|---|---|---|---|"]
        cov = r["page_coverage"]
        L.append(f"| 完整性 | 覆盖率 {cov:.0%}，告警 {len(r['issues'])} 条 | A≥95% 且无 warn；有 warn → C；无文本 → C | "
                 f"{comp.get('status', 'A')} |")
        if tabs.get("details"):
            worst_t = _worst([x.get("status", "A") for x in tabs["details"]])
            worst_c = _worst([x.get("content_status", "A") for x in tabs["details"]])
            fills = [x.get("fill_ratio") for x in tabs["details"] if x.get("fill_ratio") is not None]
            nums = [x.get("numeric_ratio") for x in tabs["details"] if x.get("numeric_ratio") is not None]
            L.append(f"| 表格·结构 | {len(tabs['details'])} 张，行宽一致率 {tabs.get('row_width_ok_rate', '-')} | "
                     f"A=无异常且填充≥80%且数字比≥20%；B=轻微异常；C=行宽不一致或填充<50% | {worst_t} |")
            L.append(f"| 表格·内容 | 填充 {min(fills) if fills else '-'}~{max(fills) if fills else '-'}、"
                     f"数字比 {min(nums) if nums else '-'}~{max(nums) if nums else '-'} | "
                     f"A=填充≥90%+表头不重复+均长≤18+数字比≥20%；B=填充≥70%且均长≤24；C=填充≥50%；D=<50% | {worst_c} |")
        if figs.get("details"):
            worst_f = _worst([x.get("status", "A") for x in figs["details"]])
            ink = [x.get("ink_ratio") for x in figs["details"] if x.get("ink_ratio") is not None]
            L.append(f"| 图 | {len(figs['details'])} 张，墨迹比 {min(ink) if ink else '-'}~{max(ink) if ink else '-'} | "
                     f"A=无异常；C=1 项；D=≥2 项（异常=缺失/尺寸<50×30/墨迹<0.1%/长宽比>12） | {worst_f} |")

        acts = r["actions"]
        L.append("")
        if not acts:
            L.append("**待处理**：无。")
        else:
            L.append(f"**待处理（{len(acts)} 项，按严重度排序）**")
            L.append("")
            L.append("| # | 等级 | 对象 | 现象 / 判据 | 建议动作 | 对应文件 |")
            L.append("|---:|---|---|---|---|---|")
            order = {"error": 0, "D": 1, "C": 2, "warn": 3, "B": 4, "info": 5}
            for i, a in enumerate(sorted(acts, key=lambda x: order.get(x["level"], 9)), 1):
                why = f"{a['issue']}" + (f"（{a['why']}）" if a.get("why") else "")
                L.append(f"| {i} | {a['level']} | `{a['element_id']}` | {why} | {a['action']} | {a['file']} |")
        samples = _sample_cells(r["document_id"], tabs)
        if samples:
            L.append("")
            L.append("**抽检建议（人工 5 分钟）**：下面这些格子最可能有问题，打开对应页面对一眼即可")
            L.append("")
            L.append("| 表 | 位置 | 当前取值 | 对照页面 |")
            L.append("|---|---|---|---|")
            for sp in samples:
                L.append(f"| `{sp['element_id']}` | 第 {sp['row']} 行 第 {sp['col']} 列 | {sp['value']} | {sp['file']} |")
        L.append("")

    L += ["## 四、口径说明", "",
          "- **表格覆盖率**是代理指标（单元格字符 / 表区字符），不是 OCR 识别率；扫描件偏低属正常，需看内容列。",
          "- **图墨迹比** = 1 − 白像素占比；线稿/坐标图本身就大面积白底，只要 >0.1% 就算有内容，"
          "所以「墨迹比低」不等于「图错了」，真正的裁剪问题看 03_图片 与 05_页面 对照。",
          "- **综合等级取最差项**：结构 A + 内容 C 的表，综合就是 C，不会因为「结构看着对」而报 A。",
          "- **抽检建议**用 element_id 哈希做确定性抽样：同一张表每次挑到同一批格子，复核结果可比。",
          "- 报告只判断「提取结果本身」是否自洽；**图框是否框住正文、公式是否截多行**这类问题由 "
          "`06_Benchmark/audit_crops.py` 负责，两者一起看才完整。", ""]
    return "\n".join(L)


def from_run(run_id: str, cfg: dict) -> tuple[dict, str]:
    """离线汇总：读取 run 目录下已生成的 *_quality.json。"""
    d = core.out_root(cfg) / "raw" / run_id
    reps = {}
    for p in d.glob("DOC-*/quality.json"):
        doc = p.parent.name
        reps[doc] = json.loads(p.read_text(encoding="utf-8"))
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
    print(f"待处理 {summary['totals']['actions']} 条；综合 "
          f"{summary['totals']['status']}")


if __name__ == "__main__":
    main()
