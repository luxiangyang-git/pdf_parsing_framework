# -*- coding: utf-8 -*-
"""文档分类：逐篇生成 doc_profile.json（类型、页指标、图注清单、建议路由）。

用法：
  python 04_Pipeline/document_classification.py --docs 004 010 --out 07_Outputs/processed/profiles
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "03_Engines"))

import framework_core as core  # noqa: E402
from layout_parser import profile_document  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="")
    ap.add_argument("--docs", nargs="*", default=[])
    ap.add_argument("--out", default="")
    ap.add_argument("--max-pages", type=int, default=0)
    a = ap.parse_args()
    cfg = core.load_config(a.config or None)
    pdf_dir = core.resolve(cfg, "original_pdf_dir")
    out = Path(a.out) if a.out else core.out_root(cfg) / "processed" / "profiles"
    out.mkdir(parents=True, exist_ok=True)
    docs = a.docs or [p.stem.replace("文献", "") for p in sorted(pdf_dir.glob("文献*.pdf"))]
    summary = []
    for d in docs:
        pdf = pdf_dir / f"文献{str(d).zfill(3)}.pdf"
        if not pdf.is_file():
            print(f"[skip] {pdf.name} 不存在"); continue
        prof = profile_document(pdf, cfg, max_pages=a.max_pages)
        p = out / f"{prof['document_id']}.profile.json"
        p.write_text(json.dumps(prof, ensure_ascii=False, indent=2), encoding="utf-8")
        c = prof["classification"]
        summary.append({"document_id": prof["document_id"], "page_count": prof["page_count"],
                        "doc_type": c["doc_type"], "median_chars": c["median_chars_per_page"],
                        "engines": "+".join(c["suggested_engines"]),
                        "captions": prof["caption_count"]})
        print(f"[ok] {prof['document_id']} pages={prof['page_count']} type={c['doc_type']} "
              f"median_chars={c['median_chars_per_page']} captions={prof['caption_count']}")
    (out / "_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"profiles -> {out}")


if __name__ == "__main__":
    main()
