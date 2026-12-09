# -*- coding: utf-8 -*-
"""OCR 解析引擎：优先读已有 OCR 缓存；无缓存时可调用独立 OCR 环境（可选）。

缓存格式（历史产物）：文献文本提取/_ocr_cache/文献0XX/pNNNN.json
  - 可能是 list[dict]（text/score/x0..y1），也可能是 dict（含 rec_texts 等）
本引擎两种都兼容；解析结果生成 element_type=text 的记录，parser_name=paddleocr。

外部环境调用：ocr_worker.py（独立 venv），通过 subprocess 执行；默认关闭，
避免把"可选工具"变成隐式依赖。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import framework_core as core

WORKER = Path(__file__).with_name("ocr_worker.py")


def _normalize_box(b: dict) -> dict | None:
    """兼容两种缓存格式：{x0,x1,y0,y1} 与 {x0,x1,yc,h}（历史缓存用 yc 中心 + 行高）。"""
    if not isinstance(b, dict) or "text" not in b:
        return None
    x0, x1 = float(b.get("x0", 0)), float(b.get("x1", 0))
    if "y0" in b and "y1" in b:
        y0, y1 = float(b["y0"]), float(b["y1"])
    elif "yc" in b and "h" in b:
        y0 = float(b["yc"]) - float(b["h"]) / 2
        y1 = float(b["yc"]) + float(b["h"]) / 2
    else:
        return None
    return {"text": str(b.get("text", "")), "score": float(b.get("score", 0.0)),
            "x0": x0, "y0": y0, "x1": x1, "y1": y1}


def _boxes_from_payload(payload) -> list[dict]:
    if isinstance(payload, dict):
        if "boxes" in payload and isinstance(payload["boxes"], list):
            return [n for n in (_normalize_box(b) for b in payload["boxes"]) if n]
        texts = payload.get("rec_texts") or []
        scores = payload.get("rec_scores") or []
        polys = payload.get("rec_polys") or payload.get("dt_polys") or []
        out = []
        for i, t in enumerate(texts):
            p = polys[i] if i < len(polys) else [[0, 0]] * 4
            xs = [float(q[0]) for q in p]; ys = [float(q[1]) for q in p]
            out.append({"text": str(t), "score": float(scores[i]) if i < len(scores) else 1.0,
                        "x0": min(xs), "y0": min(ys), "x1": max(xs), "y1": max(ys)})
        return out
    if isinstance(payload, list):
        out = []
        for b in payload:
            n = _normalize_box(b)
            if n:
                out.append(n)
        return out
    return []


def read_cache(cache_dir: Path, doc_no: str, page_no: int) -> list[dict] | None:
    for name in (f"p{page_no:04d}.json", f"p{page_no:03d}.json", f"p{page_no}.json"):
        f = cache_dir / f"文献{doc_no}" / name
        if f.is_file():
            try:
                return _boxes_from_payload(json.loads(f.read_text(encoding="utf-8")))
            except Exception:
                return None
    return None


def _run_worker(cfg: dict, pdf: Path, pages: list[int], out_json: Path) -> dict:
    py = core.env_python(cfg, "ocr")
    if not py:
        raise RuntimeError("ocr 环境未配置（environments.ocr），且本页无缓存")
    cmd = [py, str(WORKER), "--pdf", str(pdf), "--pages", ",".join(map(str, pages)),
           "--out", str(out_json)]
    cache_home = cfg.get("engines", {}).get("ocr", {}).get("cache_home")
    env = dict(**__import__("os").environ)
    if cache_home:
        env["PADDLE_PDX_CACHE_HOME"] = str(cache_home)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"ocr_worker 失败({r.returncode}): {r.stderr[-400:]}")
    return json.loads(out_json.read_text(encoding="utf-8"))


def parse_page_boxes(page_no: int, boxes: list[dict], document_id: str, run_id: str,
                     source_hash: str, parser_version: str) -> list[dict]:
    recs = []
    offset = 0
    seq = 0
    for b in sorted(boxes, key=lambda x: (x.get("y0", 0), x.get("x0", 0))):
        text = (b.get("text") or "").strip()
        if not text:
            continue
        seq += 1
        eid = core.element_id(document_id, page_no, "text", seq)
        bbox = [b["x0"], b["y0"], b["x1"], b["y1"]]
        prov = core.provenance(document_id, page_no, "paddleocr", parser_version,
                               run_id, source_hash, bbox=bbox)
        rec = core.make_record(
            eid, "text", prov, original_content=text, processed_content=text,
            quality_status="B" if float(b.get("score", 0)) >= 0.6 else "C",
            review_status="pending" if float(b.get("score", 0)) < 0.6 else "auto",
            char_start=offset, char_end=offset + len(text),
            ocr_score=round(float(b.get("score", 0)), 4),
            confidence_extraction=round(float(b.get("score", 0)), 4),
        )
        offset += len(text) + 1
        recs.append(rec)
    return recs


def parse_document(pdf_path: str | Path, cfg: dict, ctx: core.RunContext,
                   pages: list[int] | None = None,
                   document_id: str | None = None) -> list[dict]:
    p = Path(pdf_path)
    doc_no = p.stem.replace("文献", "")          # 缓存按源文件名查找，与 document_id 解耦
    document_id = document_id or core.doc_id(doc_no)
    src_hash = core.sha256_file(p)
    cache_dir = core.resolve(cfg, "ocr_cache_dir")
    version = str(cfg.get("engines", {}).get("ocr", {}).get("cache_version", "3.7.0"))
    target_pages = pages or []
    recs, missing = [], []
    for no in target_pages:
        boxes = read_cache(cache_dir, doc_no, no)
        if boxes is None:
            missing.append(no)
            continue
        recs += parse_page_boxes(no, boxes, document_id, ctx.run_id, src_hash, version)
    if missing:
        if cfg.get("engines", {}).get("ocr", {}).get("allow_external", False):
            out_json = ctx.out_dir("ocr") / f"{document_id}.ocr.json"
            data = _run_worker(cfg, p, missing, out_json)
            ctx.add_output(out_json, "ocr_raw", document_id, len(data))
            for no in missing:
                boxes = _boxes_from_payload(data.get(str(no), []))
                recs += parse_page_boxes(no, boxes, document_id, ctx.run_id, src_hash, "external")
                version = "external"
        else:
            ctx.note(f"{document_id}: 无 OCR 缓存的页 {missing}，外部 OCR 未启用（skipped）")
    return recs
