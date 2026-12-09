# -*- coding: utf-8 -*-
"""发布冒烟测试：验证框架在干净环境能复现已确认的关键行为。

不依赖历史产物、OCR 缓存或外部工具；只需要两篇文字层 PDF。
覆盖范围：
  1. 环境自举产物可用（由调用方保证 venv，本脚本只查依赖可 import）
  2. DOC-010 / DOC-013 端到端跑通，元素数量稳定
  3. v0.6.6 的 P0 修复：DOC-010 表2/表3 的 colspan / rowspan
  4. 表1 无回归（无组标题时 cell_spans 为空）

用法：
  python 06_Benchmark/smoke_test.py \
      --framework <框架目录> \
      --pdf-dir <含 文献010.pdf / 文献013.pdf 的目录> \
      --out <临时输出目录（脚本自己建子目录，不删已有内容）>

退出码：0 = 全通过，1 = 有失败项。逐项打印 PASS / FAIL + 期望值 vs 实际值。
"""
from __future__ import annotations

import argparse
import io
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

# 期望值来自 v0.6.6 人工核对过的基准；改动解析逻辑后若这些值变化，必须人工复核。
EXPECT = {
    "DOC-010": {"texts": 290, "tables": 3, "figures": 5, "formulas": 0},
    "DOC-013": {"texts": 269, "tables": 2, "figures": 3, "formulas": 7},
}

# DOC-010 每张表的形状与关键 span（table_number -> (rows, cols, 关键 span 子集)）
EXPECT_TABLES = {
    "1": (4, 6, None),   # 无组标题 -> cell_spans 必须为空
    "2": (5, 6, [
        {"row": 0, "col": 1, "colspan": 2, "rowspan": 1, "text": "粒径/μm"},
        {"row": 1, "col": 1, "colspan": 1, "rowspan": 1, "text": "D50"},
        {"row": 1, "col": 2, "colspan": 1, "rowspan": 1, "text": "D90"},
        {"row": 0, "col": 0, "colspan": 1, "rowspan": 2, "text": "样品编号"},
    ]),
    "3": (5, 6, [
        {"row": 0, "col": 4, "colspan": 2, "rowspan": 1, "text": "磁性能"},
        {"row": 1, "col": 4, "colspan": 1, "rowspan": 1, "text": "铁损P17/50 W/kg"},
        {"row": 1, "col": 5, "colspan": 1, "rowspan": 1, "text": "磁感应强度 B8/T"},
    ]),
}


class Results:
    def __init__(self):
        self.n = 0
        self.bad = []

    def check(self, ok: bool, name: str, detail: str = ""):
        self.n += 1
        tag = "PASS" if ok else "FAIL"
        print(f"  [{tag}] {name}" + (f"  {detail}" if detail else ""))
        if not ok:
            self.bad.append(name)


def read_ir(path: Path) -> list[dict]:
    out = []
    with io.open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                out.append(json.loads(line))
    return out


def span_key(s: dict) -> tuple:
    return (s.get("row"), s.get("col"), s.get("colspan"),
            s.get("rowspan"), s.get("text"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--framework", default=str(ROOT), help="框架根目录")
    ap.add_argument("--pdf-dir", default="", help="含 文献010.pdf / 文献013.pdf 的目录")
    ap.add_argument("--python", default=sys.executable, help="venv 的 python.exe")
    ap.add_argument("--out", default="", help="输出根目录；留空则建临时目录")
    args = ap.parse_args()

    framework = Path(args.framework).resolve()
    orchestrator = framework / "04_Pipeline" / "parsing_orchestrator.py"
    if not orchestrator.is_file():
        print(f"找不到主入口：{orchestrator}")
        return 1

    if args.pdf_dir:
        pdf_dir = Path(args.pdf_dir).resolve()
    else:
        pdf_dir = framework.parent / "Original-literature"
    missing = [d for d in ("010", "013") if not (pdf_dir / f"文献{d}.pdf").is_file()]
    if missing:
        print(f"缺少 PDF：{[str(pdf_dir / f'文献{d}.pdf') for d in missing]}")
        print("用 --pdf-dir 指定语料目录（语料不随框架发布）。")
        return 1

    own_tmp = not args.out
    out = Path(args.out).resolve() if args.out else Path(tempfile.mkdtemp(prefix="pdf_smoke_"))
    out.mkdir(parents=True, exist_ok=True)

    print("=== 发布冒烟测试 ===")
    print(f"框架：{framework}")
    print(f"语料：{pdf_dir}")
    print(f"输出：{out}")
    r = Results()

    # 0) 依赖
    print("\n[0] 依赖检查")
    probe = subprocess.run(
        [args.python, "-c", "import pymupdf,yaml,PIL;print(pymupdf.VersionBind)"],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    r.check(probe.returncode == 0, "pymupdf / PyYAML / Pillow 可导入",
            (probe.stdout or probe.stderr).strip()[:80])

    # 1) 端到端
    print("\n[1] 端到端解析")
    run = subprocess.run(
        [args.python, str(orchestrator), "--docs", "010", "013",
         "--pdf-map", str(_write_map(out, pdf_dir)),
         "--outputs-root", str(out), "--run-id", "SMOKE"],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    r.check(run.returncode == 0, "解析进程退出码 0",
            (run.stderr or "").strip()[-160:] if run.returncode else "")

    irs = {}
    for doc in EXPECT:
        p = out / "processed" / doc / "ir.jsonl"
        if p.is_file():
            irs[doc] = read_ir(p)
        else:
            irs[doc] = []
        r.check(bool(irs[doc]), f"{doc} 产出 ir.jsonl")

    # 2) 元素数量
    print("\n[2] 元素数量（与 v0.6.6 基准一致）")
    for doc, exp in EXPECT.items():
        rows = irs.get(doc, [])
        got = {k: sum(1 for x in rows if x.get("element_type") == k)
               for k in ("text", "table", "figure", "formula")}
        want = {k.replace("s", ""): v for k, v in exp.items()}
        r.check(all(got[k] == v for k, v in want.items()),
                f"{doc} text/table/figure/formula",
                f"期望 {want} 实际 {got}")

    # 3) colspan / rowspan（P0 修复）
    print("\n[3] 表结构：colspan / rowspan（v0.6.6 P0）")
    tables = {}
    for x in irs.get("DOC-010", []):
        if x.get("element_type") == "table":
            tables[str(x.get("table_number"))] = x

    for num, (nrow, ncol, spans_exp) in EXPECT_TABLES.items():
        t = tables.get(num)
        if not t:
            r.check(False, f"表{num} 存在")
            continue
        cells = t.get("cells") or []
        r.check(len(cells) == nrow and max((len(c) for c in cells), default=0) == ncol,
                f"表{num} 形状 {nrow}x{ncol}",
                f"实际 {len(cells)}x{max((len(c) for c in cells), default=0)}")
        spans = t.get("cell_spans") or []
        if spans_exp is None:
            r.check(not spans, f"表{num} 无组标题时 cell_spans 为空",
                    f"实际 {len(spans)} 条")
        else:
            have = {span_key(s) for s in spans}
            miss = [s for s in spans_exp if span_key(s) not in have]
            r.check(not miss, f"表{num} 关键 span {len(spans_exp)} 条",
                    f"缺 {miss}" if miss else f"实际 {len(spans)} 条")

    # 总结
    print("\n" + "=" * 56)
    if r.bad:
        print(f"FAIL {len(r.bad)}/{r.n}：" + "；".join(r.bad))
        rc = 1
    else:
        print(f"PASS {r.n}/{r.n} —— 干净环境可复现全部关键行为")
        rc = 0
    print("=" * 56)

    if own_tmp:
        shutil.rmtree(out, ignore_errors=True)
    return rc


def _write_map(out: Path, pdf_dir: Path) -> Path:
    """生成临时 pdf-map，避免依赖框架外的 Original-literature 相对路径。"""
    p = out / "smoke_pdf_map.csv"
    with io.open(p, "w", encoding="utf-8", newline="") as f:
        f.write("document_id,pdf_path\n")
        for d in ("010", "013"):
            f.write(f"DOC-{d},{pdf_dir / f'文献{d}.pdf'}\n")
    return p


if __name__ == "__main__":
    sys.exit(main())
