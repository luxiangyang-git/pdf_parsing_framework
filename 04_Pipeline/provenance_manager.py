# -*- coding: utf-8 -*-
"""溯源管理：run 记录、输入哈希、输出清单、IR 溯源字段审计。

设计原则（R1A 数据规范）：
  - 每次解析一个新 extraction_run_id，禁止复用/覆盖；
  - 每个对象必须能回答：哪个工具、哪个版本、什么参数、从哪一页哪个框来；
  - run.json 与 IR 分离：run.json 记录"这次运行"，IR 记录"这个对象"。
"""
from __future__ import annotations

import json
from pathlib import Path

import framework_core as core

REQUIRED = ("document_id", "page_id", "parser_name", "parser_version",
            "extraction_run_id", "source_file_hash")


def create_run(cfg: dict, documents: list[str], params: dict | None = None,
               parser: str = "orchestrator", parser_version: str = "",
               run_id: str | None = None,
               pdf_paths: dict[str, str] | None = None) -> core.RunContext:
    import pymupdf
    ctx = core.RunContext(cfg, parser=parser or "orchestrator",
                          parser_version=parser_version or str(pymupdf.VersionBind),
                          documents=documents, params=params, run_id=run_id,
                          pdf_paths=pdf_paths)
    # 记一笔"这次跑到哪个输出根"，否则用了 --outputs-root 之后下游按 run_id 找不到
    core.register_outputs(ctx.run_id, core.out_root(cfg))
    return ctx


def audit_records(records: list[dict]) -> dict:
    """逐条检查溯源字段；返回缺失统计与样例。"""
    missing = {k: 0 for k in REQUIRED}
    bad_bbox = 0
    bad_id = 0
    seen = set()
    dup = 0
    for r in records:
        for k in REQUIRED:
            if not r.get(k):
                missing[k] += 1
        b = r.get("bounding_box")
        if b is not None and not (isinstance(b, list) and len(b) == 4 and b[0] < b[2] and b[1] < b[3]):
            bad_bbox += 1
        eid = r.get("element_id", "")
        if not eid or len(eid.split("-")) < 5:
            bad_id += 1
        if eid in seen:
            dup += 1
        seen.add(eid)
    return {"total": len(records), "missing": {k: v for k, v in missing.items() if v},
            "bad_bbox": bad_bbox, "bad_element_id": bad_id, "duplicate_element_id": dup,
            "ok": not any(missing.values()) and not bad_bbox and not bad_id and not dup}


def write_manifest(path: str | Path, records: list[dict], run_id: str):
    """输出对象级清单：element_id / type / page / parser / quality，便于外部核对。"""
    import csv
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    cols = ["element_id", "element_type", "document_id", "page_number", "parser_name",
            "parser_version", "quality_status", "review_status", "extraction_run_id"]
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in records:
            w.writerow({**{k: r.get(k) for k in cols}, "extraction_run_id": run_id})
    return p


def describe(cfg: dict) -> dict:
    return {
        "framework_version": cfg.get("framework", {}).get("version"),
        "required_fields": list(REQUIRED),
        "run_record": "07_Outputs/raw/<run_id>/run.json",
        "ir": "07_Outputs/processed/<DOC>/ir.jsonl",
    }
