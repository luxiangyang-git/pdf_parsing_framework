# -*- coding: utf-8 -*-
"""把审核单的勾选结果回写成 annotations.csv（**cells_json 原样保留**）。

规则：
  - 每行必须且只能勾一个（通过 / 存疑 / 删除），否则报错并列出问题行；
  - 通过 → status=specific；存疑 → status=unclear；删除 → 该行不进 GT；
  - 备注列非空时覆盖 note 字段（写清"为什么存疑"，便于复查）。

用法：
  python 06_Benchmark/build_annotations.py
  python 06_Benchmark/build_annotations.py --sheet review_sheet.csv --out .../annotations.csv
"""
from __future__ import annotations

import argparse
import csv
import io
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GT = ROOT / "06_Benchmark" / "ground_truth"

COLS = {"通过": "specific", "存疑": "unclear", "删除": None}


def read_sheet(path: Path) -> list[dict]:
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True)
        ws = wb["审核单"] if "审核单" in wb.sheetnames else wb.active
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            return []
        head = [str(h or "").strip() for h in rows[0]]
        return [dict(zip(head, r)) for r in rows[1:] if any(r)]
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sheet", default=str(GT / "review_sheet.xlsx"))
    ap.add_argument("--draft", default=str(GT / "annotations_draft.csv"))
    ap.add_argument("--out", default=str(GT / "annotations.csv"))
    a = ap.parse_args()

    sheet_path = Path(a.sheet)
    if not sheet_path.is_file():
        raise SystemExit(f"审核单不存在：{sheet_path}（先跑 make_review_sheet.py）")
    sheet = read_sheet(sheet_path)
    draft = list(csv.DictReader(io.open(a.draft, encoding="utf-8-sig")))
    if not sheet:
        raise SystemExit("审核单为空")
    if len(sheet) != len(draft):
        raise SystemExit(f"行数不一致：审核单 {len(sheet)} 行 / 草稿 {len(draft)} 行")

    problems, chosen = [], {}
    for r in sheet:
        idx = int(str(r.get("编号") or 0).strip() or 0)
        flags = [k for k in COLS if str(r.get(k) or "").strip().upper() == "Y"]
        if idx <= 0:
            problems.append(f"编号非法：{r.get('编号')!r}")
            continue
        if not flags:
            continue                      # 留空 → 归入"未勾选"，不逐条报
        if len(flags) > 1:
            problems.append(f"第 {idx} 行勾了 {len(flags)} 个（{'、'.join(flags)}）")
            continue
        chosen[idx] = (flags[0], str(r.get("备注") or "").strip())

    unmarked = [i for i in range(1, len(draft) + 1) if i not in chosen]
    if problems or unmarked:
        print("✗ 审核单还不完整，未生成 annotations.csv：")
        for p in problems:
            print("   -", p)
        if unmarked:
            print("   - 未勾选的行：", ", ".join(map(str, unmarked)))
        raise SystemExit(1)

    out_rows, stat = [], {"specific": 0, "unclear": 0, "deleted": 0}
    for i, d in enumerate(draft, 1):
        flag, note = chosen[i]
        if flag == "删除":
            stat["deleted"] += 1
            continue
        row = dict(d)
        row["status"] = COLS[flag]
        row["annotator"] = row.get("annotator") or "human"
        if note:
            row["note"] = note
        elif flag == "存疑":
            row["note"] = row.get("note") or "人工判定存疑"
        stat[COLS[flag]] += 1
        out_rows.append(row)

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(draft[0].keys()))
        w.writeheader()
        w.writerows(out_rows)

    print(f"✓ -> {out}")
    print(f"  通过 {stat['specific']} 行 / 存疑 {stat['unclear']} 行 / 删除 {stat['deleted']} 行"
          f"（共 {len(draft)} 行）")
    print(f"  下一步：python 06_Benchmark/evaluation_metrics.py --gt {out.name} --pred 07_Outputs/processed")


if __name__ == "__main__":
    main()
