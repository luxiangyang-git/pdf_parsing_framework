# -*- coding: utf-8 -*-
"""OCR 工作进程：在独立 OCR 环境（含 paddleocr）中运行，供 ocr_parser 通过 subprocess 调用。

用法：
  <ocr env python> ocr_worker.py --pdf <pdf> --pages 1,2,3 --out boxes.json
输出：
  {"1": [{"text":..., "score":..., "x0":...}], ...}

注意：本文件只依赖 pymupdf + paddleocr；若环境缺少 pymupdf，可用 --dpi 之外的参数跳过渲染，
改为读取外部图片（本框架默认要求 pymupdf，保持与主环境一致）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

LOW_CONF = 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--pages", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("--det-len", type=int, default=1600)
    a = ap.parse_args()

    os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
    import pymupdf
    from paddleocr import PaddleOCR

    ocr = PaddleOCR(lang="ch", use_doc_orientation_classify=False,
                    use_doc_unwarping=False, use_textline_orientation=False,
                    text_det_limit_side_len=a.det_len, text_det_limit_type="max")

    pages = [int(x) for x in a.pages.split(",") if x.strip()]
    doc = pymupdf.open(a.pdf)
    out = {}
    try:
        for no in pages:
            page = doc[no - 1]
            pix = page.get_pixmap(dpi=a.dpi)
            tmp = Path(a.out).with_suffix(f".p{no}.png")
            pix.save(str(tmp))
            res = ocr.predict(str(tmp))
            r0 = res[0]
            d = r0.json if callable(getattr(r0, "json", None)) else r0.json
            d = d.get("res", d) if isinstance(d, dict) else {}
            texts = d.get("rec_texts") or []
            scores = d.get("rec_scores") or []
            polys = d.get("rec_polys") or d.get("dt_polys") or []
            boxes = []
            for i, t in enumerate(texts):
                p = polys[i]
                xs = [float(q[0]) for q in p]; ys = [float(q[1]) for q in p]
                boxes.append({"text": str(t),
                              "score": float(scores[i]) if i < len(scores) else 1.0,
                              "x0": round(min(xs), 2), "y0": round(min(ys), 2),
                              "x1": round(max(xs), 2), "y1": round(max(ys), 2)})
            out[str(no)] = boxes
            tmp.unlink(missing_ok=True)
    finally:
        doc.close()
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"ok: {len(out)} pages -> {a.out}")


if __name__ == "__main__":
    sys.exit(main())
