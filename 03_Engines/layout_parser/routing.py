# -*- coding: utf-8 -*-
"""路由规则解释器：把 doc_profile 的统计量代入 02_Configuration/routing_rules.yaml。

只支持六种比较运算（< <= > >= == !=），变量必须来自 stats 键；未知变量或表达式直接报错，
避免"规则写了但不生效"的静默失败。
"""
from __future__ import annotations

import operator
import re
from pathlib import Path

import framework_core as core
from .profile import classify_document

_OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt,
        ">=": operator.ge, "==": operator.eq, "!=": operator.ne}
_EXPR = re.compile(r"^\s*([a-z_]+)\s*(<=|>=|==|!=|<|>)\s*(-?[\d.]+)\s*$")


def stats_of(pages: list[dict]) -> dict:
    n = max(1, len(pages))
    chars = sorted(p["chars"] for p in pages)
    return {
        "page_count": len(pages),
        "median_chars_per_page": chars[len(chars) // 2] if chars else 0,
        "empty_page_ratio": sum(1 for c in chars if c == 0) / n,
        "image_page_ratio": sum(1 for p in pages if p["images"] > 0) / n,
        "line_page_ratio": sum(1 for p in pages if p["line_drawings"] > 5) / n,
        "two_column_ratio": sum(1 for p in pages if p["two_column_hint"]) / n,
    }


def _eval(expr: str, stats: dict) -> bool:
    m = _EXPR.match(expr)
    if not m:
        raise ValueError(f"无法解析条件表达式: {expr!r}")
    var, op, val = m.group(1), m.group(2), float(m.group(3))
    if var not in stats:
        raise KeyError(f"条件引用了未知变量 {var}")
    return _OPS[op](float(stats[var]), val)


def load_rules(path: str | Path) -> dict:
    import yaml
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def route(pages: list[dict], cfg: dict) -> dict:
    """返回 {doc_type, engines, matched_rule, stats, reasons}；规则缺失时退回内置逻辑。"""
    stats = stats_of(pages)
    rules_path = Path(cfg.get("routing", {}).get("rules_path", ""))
    if not rules_path.is_absolute():
        rules_path = core.FRAMEWORK_ROOT / cfg.get("routing", {}).get("rules_path", "02_Configuration/routing_rules.yaml")
    if not rules_path.is_file():
        base = classify_document(pages, cfg)
        base["matched_rule"] = "builtin"
        base["stats"] = stats
        return base
    doc = load_rules(rules_path)
    for rule in doc.get("rules", []):
        try:
            ok = all(_eval(e, stats) for e in rule.get("when", []))
        except (ValueError, KeyError) as e:
            raise RuntimeError(f"路由规则 {rule.get('id')} 配置错误: {e}")
        if ok:
            return {"doc_type": rule["doc_type"], "engines": list(rule["engines"]),
                    "matched_rule": rule["id"], "note": rule.get("note", ""),
                    "stats": {k: round(v, 3) if isinstance(v, float) else v for k, v in stats.items()}}
    fb = doc.get("fallback", {"doc_type": "low_text",
                              "engines": ["layout", "text", "ocr", "table", "figure", "formula"]})
    return {"doc_type": fb["doc_type"], "engines": list(fb["engines"]),
            "matched_rule": "fallback", "stats": {k: round(v, 3) if isinstance(v, float) else v
                                                  for k, v in stats.items()}}
