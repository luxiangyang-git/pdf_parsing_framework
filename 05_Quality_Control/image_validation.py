# -*- coding: utf-8 -*-
"""图片质量校验：文件可读、尺寸、空白率、bbox 越界。"""
from __future__ import annotations

from pathlib import Path

import framework_core as core


def validate_figure(rec: dict, cfg: dict) -> dict:
    issues = []
    path = rec.get("image_path")
    if not path:
        full = None
    elif Path(path).is_absolute():
        full = Path(path)
    else:                                   # 相对路径以 07_Outputs（outputs_root）为基准
        full = core.out_root(cfg) / path
    w = h = 0
    blank = None
    if not path or not full or not full.is_file():
        issues.append("图片文件缺失")
    else:
        try:
            from PIL import Image
            im = Image.open(full).convert("L")
            w, h = im.size
            px = list(im.getdata())
            blank = sum(1 for v in px if v > 245) / max(1, len(px))
            im.close()
            if w < 50 or h < 30:
                issues.append(f"尺寸过小 {w}x{h}")
            # "近空白"不能用"白像素比例 > 0.98"判定：线稿/坐标图本身就是大面白底，
            # 实测 DOC-002 的装置图白底占 98.1%，被判成"近空白 C"，而裁图内容完整。
            # 改为看**墨迹绝对比例**：<0.1% 才算空白；0.1%–5% 视为线稿（正常）。
            ink = 1.0 - blank
            if ink < 0.001:
                issues.append("近空白")
            if h and w / h > 12:
                issues.append("细长条")
        except Exception as e:
            issues.append(f"无法读取: {type(e).__name__}")
    bbox = rec.get("bounding_box")
    if not bbox:
        issues.append("无 bbox")
    status = "A" if not issues else ("C" if len(issues) == 1 else "D")
    return {"element_id": rec["element_id"], "page": rec["page_number"],
            "w": w, "h": h, "blank_ratio": round(blank, 3) if blank is not None else None,
            "ink_ratio": round(1.0 - blank, 4) if blank is not None else None,
            "caption": (rec.get("caption") or "")[:40], "issues": issues, "status": status}


def validate(records: list[dict], cfg: dict) -> dict:
    figs = [r for r in records if r["element_type"] == "figure"]
    rows = [validate_figure(f, cfg) for f in figs]
    by_status = {}
    for r in rows:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    return {"figures": len(figs), "by_status": by_status,
            # 保留旧字段名以免下游断链，但语义改为"墨迹低于 0.1% 的张数"
            "blank_over_98": sum(1 for r in rows if r["issues"] and "近空白" in " ".join(r["issues"])),
            "details": rows}
