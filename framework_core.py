# -*- coding: utf-8 -*-
"""PDF Parsing Framework —— 公共核心（配置、ID、溯源、IR、几何工具）。

所有引擎与流水线脚本都通过 `import framework_core as core` 使用本模块。
不依赖 PyMuPDF，只有需要读 PDF 的模块才 import pymupdf。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

FRAMEWORK_ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = FRAMEWORK_ROOT / "02_Configuration" / "parser_config.yaml"

DOC_RE = re.compile(r"^DOC-(\d{3})$")
PAGE_RE = re.compile(r"^DOC-(\d{3})-P(\d{3})$")
CAPTION_RE = re.compile(
    r"^\s*(?:(?:续\s*)?表|(?i:table)|图|(?i:fig(?:ure)?s?\.?))\s*[,，、:：.．]?\s*"
    # 编号后允许紧跟中文（中文期刊图注普遍写 "图3-3氨水过量系数..."：编号与标题之间无空格）
    r"(\d{1,2}(?:\s*[-–—.．]\s*\d{1,2}){0,2}|[IVX]{1,4})(?=[\s.．,，:：)）\u4e00-\u9fff]|$)",
)
FORMULA_NO_RE = re.compile(r"[\(（]\s*(\d{1,2}(?:\s*[-–—.．]\s*\d{1,2}){0,2})\s*[\)）]\s*$")


# ------------------------------------------------------------------ 配置
def load_config(path: str | Path | None = None) -> dict:
    """读取 YAML 配置。PyYAML 是 pymupdf 2.1 的传递依赖，已在新环境固定。"""
    import yaml  # noqa: WPS433
    p = Path(path) if path else DEFAULT_CONFIG
    with open(p, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    cfg["_config_path"] = str(p)
    return cfg


def project_root(cfg: dict) -> Path:
    p = Path(cfg.get("paths", {}).get("project_root", ""))
    if not p.is_absolute():
        p = (FRAMEWORK_ROOT / p).resolve()
    return p


def out_root(cfg: dict) -> Path:
    p = Path(cfg.get("paths", {}).get("outputs_root", "07_Outputs"))
    return p if p.is_absolute() else (FRAMEWORK_ROOT / p)


def resolve(cfg: dict, key: str, default: str = "") -> Path:
    """把配置里的相对路径解析为绝对路径（相对 project_root）。"""
    raw = cfg.get("paths", {}).get(key, default)
    p = Path(raw)
    return p if p.is_absolute() else (project_root(cfg) / p)


# ------------------------------------------------------------------ 哈希与 ID
_HASH_CACHE: dict[str, str] = {}


def sha256_file(path: str | Path, cache: bool = True) -> str:
    p = str(Path(path).resolve())
    if cache and p in _HASH_CACHE:
        return _HASH_CACHE[p]
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    v = h.hexdigest()
    if cache:
        _HASH_CACHE[p] = v
    return v


#: 外部语料的 PDF 命名可能是 文献010.pdf / 010.pdf / 10.pdf，按此顺序尝试
PDF_PATTERNS = ("文献{n:03d}.pdf", "文献{n}.pdf", "{n:03d}.pdf", "{n:02d}.pdf", "{n}.pdf")


def find_pdf(pdf_dir: str | Path, num: str | int) -> Path:
    """按常见命名规则定位 PDF；全部失败时抛出带候选清单的 FileNotFoundError。"""
    d = Path(pdf_dir)
    n = int(num)
    tried = []
    for pat in PDF_PATTERNS:
        p = d / pat.format(n=n)
        tried.append(p.name)
        if p.is_file():
            return p
    raise FileNotFoundError(f"未找到 PDF：{d}（已尝试 {', '.join(tried)}）")


def rel_path(path: str | Path, cfg: dict) -> str:
    """输出根下的产物记录为相对路径；不在输出根下时退回绝对路径（外部语料场景）。"""
    p = Path(path)
    try:
        return p.relative_to(out_root(cfg)).as_posix()
    except ValueError:
        return str(p)


def doc_id(num: str | int) -> str:
    return f"DOC-{int(num):03d}"


def doc_num(document_id: str) -> str:
    m = DOC_RE.match(document_id)
    if not m:
        raise ValueError(f"bad document_id: {document_id}")
    return m.group(1)


def page_id(document_id: str, page: int) -> str:
    return f"{document_id}-P{int(page):03d}"


def element_id(document_id: str, page: int, kind: str, seq: int) -> str:
    kinds = {"text": "TX", "table": "TB", "figure": "FG", "formula": "EQ"}
    if kind not in kinds:
        raise ValueError(f"bad kind: {kind}")
    # 上限从 99 放宽到 999：整页密排文本（如 test-2/07.pdf）单页块数会超过 99，
    # 旧限制会抛 ValueError 让**整篇**被丢掉（只留 doc_profile.json）。
    # 1-99 仍按两位输出，保持与历史 IR/GT 的 ID 一致；100+ 自然变成三位。
    if not 1 <= int(seq) <= 999:
        raise ValueError("seq must be 1..999")
    return f"{page_id(document_id, page)}-{kinds[kind]}{int(seq):02d}"


def new_run_id(prefix: str = "RUN") -> str:
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{prefix}-{ts}-{secrets.token_hex(2).upper()}"


# ------------------------------------------------------------------ 运行上下文
class RunContext:
    """一次解析运行的记录器：run_id、输入哈希、输出清单、状态。"""

    def __init__(self, cfg: dict, parser: str, parser_version: str,
                 documents: Iterable[str], params: dict | None = None,
                 run_id: str | None = None, pdf_paths: dict[str, str | Path] | None = None):
        self.cfg = cfg
        self.run_id = run_id or new_run_id()
        self.parser = parser
        self.parser_version = parser_version
        self.started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.finished_at: str | None = None
        self.status = "running"
        self.params = params or {}
        self.inputs: list[dict] = []
        self.outputs: list[dict] = []
        self.notes: list[str] = []
        self.documents = list(documents)
        for d in self.documents:
            pdf = Path(pdf_paths[d]) if pdf_paths and d in pdf_paths else find_pdf(
                resolve(cfg, "original_pdf_dir"), doc_num(d))
            self.inputs.append({
                "document_id": d, "path": str(pdf), "exists": pdf.is_file(),
                "sha256": sha256_file(pdf) if pdf.is_file() else None,
            })

    @property
    def dir(self) -> Path:
        return out_root(self.cfg) / "raw" / self.run_id

    def out_dir(self, *parts: str) -> Path:
        p = self.dir.joinpath(*parts)
        p.mkdir(parents=True, exist_ok=True)
        return p

    def add_output(self, path: str | Path, kind: str, document_id: str = "", count: int = 0):
        p = Path(path)
        # 输出路径记为相对 outputs_root 的形式：整个输出目录可整体搬移/归档，
        # 溯源不受绝对路径影响（Agent 沙箱等只能写特定目录的场景尤其需要）。
        rec = {"kind": kind, "path": rel_path(p, self.cfg), "document_id": document_id, "count": count}
        try:
            rec["bytes"] = p.stat().st_size
            rec["sha256"] = sha256_file(p)
        except OSError:
            rec["bytes"] = 0
        self.outputs.append(rec)

    def note(self, msg: str):
        self.notes.append(msg)

    def finish(self, status: str = "success"):
        self.status = status
        self.finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.write()

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "status": self.status,
            "parser": self.parser,
            "parser_version": self.parser_version,
            "params": self.params,
            "inputs": self.inputs,
            "outputs": self.outputs,
            "notes": self.notes,
            "host": socket.gethostname(),
            "python_version": sys.version.split()[0],
            "framework_version": self.cfg.get("framework", {}).get("version", "0.0.0"),
        }

    def write(self) -> Path:
        p = self.dir / "run.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.parent.joinpath("_run_written").touch(exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return p


# ------------------------------------------------------------------ IR
def provenance(document_id: str, page: int, parser_name: str, parser_version: str,
               run_id: str, source_hash: str, bbox=None,
               printed_page: str | None = None, legacy_id: str = "") -> dict:
    doc = document_id if document_id.startswith("DOC-") else doc_id(document_id)
    return {
        "document_id": doc,
        "page_id": page_id(doc, page),
        "page_number": int(page),
        "printed_page": printed_page,
        "parser_name": parser_name,
        "parser_version": str(parser_version),
        "extraction_run_id": run_id,
        "source_file_hash": source_hash,
        "bounding_box": [round(float(v), 2) for v in bbox] if bbox else None,
        "legacy_id": legacy_id or None,
    }


IR_REQUIRED = ("element_id", "element_type", "document_id", "page_id", "page_number",
               "parser_name", "parser_version", "extraction_run_id", "source_file_hash")


def make_record(element_id: str, element_type: str, prov: dict, original_content: Any,
                processed_content: Any = None, quality_status: str = "C",
                review_status: str = "pending", **extra) -> dict:
    rec = {"element_id": element_id, "element_type": element_type}
    rec.update(prov)
    rec["original_content"] = original_content
    rec["processed_content"] = processed_content
    rec["quality_status"] = quality_status
    rec["review_status"] = review_status
    rec["confidence_extraction"] = extra.pop("confidence_extraction", None)
    rec["confidence_semantic"] = None
    rec.update(extra)
    return rec


def validate_record(rec: dict) -> list[str]:
    miss = [k for k in IR_REQUIRED if not rec.get(k)]
    errs = [f"missing:{k}" for k in miss]
    if rec.get("element_type") not in {"text", "table", "figure", "formula"}:
        errs.append("bad:element_type")
    bbox = rec.get("bounding_box")
    if bbox is not None:
        if not (isinstance(bbox, (list, tuple)) and len(bbox) == 4):
            errs.append("bad:bbox")
        elif not (bbox[0] < bbox[2] and bbox[1] < bbox[3]):
            errs.append("bad:bbox_order")
    return errs


def write_jsonl(path: str | Path, records: Iterable[dict]) -> int:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            n += 1
    return n


def read_jsonl(path: str | Path) -> list[dict]:
    p = Path(path)
    if not p.is_file():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


# ------------------------------------------------------------------ 几何
def bbox_iou(a, b) -> float:
    if not a or not b:
        return 0.0
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    aa = (a[2] - a[0]) * (a[3] - a[1])
    bb = (b[2] - b[0]) * (b[3] - b[1])
    return inter / max(1e-6, aa + bb - inter)


def bbox_union(a, b):
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def clamp_bbox(bbox, page_rect):
    x0, y0, x1, y1 = bbox
    return [max(page_rect.x0, x0), max(page_rect.y0, y0),
            min(page_rect.x1, x1), min(page_rect.y1, y1)]


# ------------------------------------------------------------------ 文本工具
def norm_ws(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def caption_number(text: str) -> tuple[str, str] | None:
    """返回 (类型, 编号)，类型 ∈ {table, figure}；不是图注返回 None。"""
    m = CAPTION_RE.match(text or "")
    if not m:
        return None
    head = (text or "").lstrip()
    kind = "table" if re.match(r"^(续\s*)?(表|(?i:table))", head) else "figure"
    return kind, re.sub(r"[\s．.]", lambda x: "-" if x.group(0) != " " else "", m.group(1))


def formula_number(text: str) -> str | None:
    m = FORMULA_NO_RE.search(text or "")
    return m.group(1).replace(" ", "") if m else None


def jsonable(o: Any) -> Any:
    if isinstance(o, (str, int, float, bool)) or o is None:
        return o
    if isinstance(o, dict):
        return {k: jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [jsonable(v) for v in o]
    return str(o)


# 可选环境在 auto 模式下的约定位置。相对 FRAMEWORK_ROOT 逐级向上探测，
# 因此无论框架 clone 到哪里、环境放在框架内还是上方某级目录，都能自动找到。
# 本机现有布局：框架在 <根>/test-1/ 下、环境在 <根>/_tools/ 下，命中 "../../_tools/..."。
_ENV_HINTS: dict[str, tuple[str, ...]] = {
    "ocr": (
        "_tools/paddleocr/venv/Scripts/python.exe",
        "_tools/paddleocr/venv/bin/python",
        "_envs/paddleocr/Scripts/python.exe",
        "_envs/paddleocr/bin/python",
    ),
}


def _ascend_find(rel: str, start: Path | None = None, want_dir: bool = False,
                 max_levels: int = 8) -> Path | None:
    """从 start（默认框架根）逐级向上查找 <level>/<rel>。

    命中文件（want_dir=False）或目录（want_dir=True）即返回绝对路径；找不到返回 None。
    这是"可移植"的核心：不写死盘符/用户名，只约定相对位置。
    """
    cur = (start or FRAMEWORK_ROOT).resolve()
    for _ in range(max_levels):
        cand = cur / rel
        if (cand.is_dir() if want_dir else cand.is_file()):
            return cand.resolve()
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def env_python(cfg: dict, key: str) -> str | None:
    """取某个可选环境的解释器路径；"auto" 表示按约定位置探测（或 baseline 用当前解释器）。

    - `environments.baseline: auto` → 用跑脚本的这个 Python，换机器零配置。
    - `environments.ocr: auto` → 按 _ENV_HINTS 向上探测，找不到即视为未配置
      （文字层 PDF 完全不受影响；扫描件增强才需要它）。
    - 填绝对路径 → 直接校验；填相对路径 → 相对框架根解析。
    """
    raw = str(cfg.get("environments", {}).get(key) or "").strip()
    if key == "baseline" and (not raw or raw.lower() == "auto"):
        return sys.executable
    if not raw or raw.lower() == "auto":
        for rel in _ENV_HINTS.get(key, ()):
            hit = _ascend_find(rel)
            if hit:
                return str(hit)
        return None
    p = Path(raw)
    if not p.is_absolute():
        p = FRAMEWORK_ROOT / p
    return str(p) if p.is_file() else None


def detect_cache_home(cfg: dict) -> str | None:
    """PaddleOCR 模型缓存目录；必须是纯 ASCII 路径（paddle C++ 层打不开中文路径）。

    `auto` = 从框架根逐级向上找名为 paddle_models 的目录，且路径全 ASCII；
    找不到返回 None，让 PaddleOCR 用自己的默认缓存位置。
    也可在 engines.ocr.cache_home 直接填绝对路径覆盖。
    """
    raw = str(cfg.get("engines", {}).get("ocr", {}).get("cache_home") or "").strip()
    if not raw or raw.lower() == "auto":
        hit = _ascend_find("paddle_models", want_dir=True)
        if hit and hit.as_posix().isascii():
            return str(hit)
        return None
    return raw


def ensure_dir(p: str | Path) -> Path:
    q = Path(p)
    q.mkdir(parents=True, exist_ok=True)
    return q


# ---------------- 输出根注册表：让下游工具按 run_id 自己找过去 ----------------
# 背景：--outputs-root 可以把产物写到任意目录，但历史工具默认只看
# 配置里的 07_Outputs，于是"换过输出位置就找不到 IR"。这里记一份注册表，
# 每次 create_run 追加一条，下游按 run_id 反查，跨盘/跨目录都能定位。

REGISTRY_FILE = FRAMEWORK_ROOT / "outputs_registry.json"


def registry_load() -> list[dict]:
    p = REGISTRY_FILE
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def register_outputs(run_id: str, root: str | Path, keep: int = 80) -> None:
    """记录一次运行的输出根；同一 (run_id, root) 去重，只留最近 keep 条。"""
    entries = [e for e in registry_load()
               if not (e.get("run_id") == run_id and e.get("outputs_root") == str(root))]
    entries.append({"run_id": run_id, "outputs_root": str(root),
                    "at": datetime.now().isoformat(timespec="seconds")})
    try:
        REGISTRY_FILE.write_text(json.dumps(entries[-keep:], ensure_ascii=False, indent=1),
                                 encoding="utf-8")
    except Exception:
        pass          # 只读环境/权限不足时不阻断主流程


def _has_run(root: Path, run_id: str) -> bool:
    return (Path(root) / "raw" / run_id / "run.json").is_file()


def run_dir(cfg: dict, run_id: str) -> Path | None:
    """按 run_id 定位 raw 运行目录：先看配置的输出根，再看注册表里的其它根。"""
    cand = out_root(cfg) / "raw" / run_id
    if _has_run(out_root(cfg), run_id):
        return cand
    for e in reversed(registry_load()):
        if e.get("run_id") and e["run_id"] != run_id:
            continue
        root = Path(e.get("outputs_root") or "")
        if root.is_dir() and _has_run(root, run_id):
            return root / "raw" / run_id
    return None


def outputs_root_of_run(cfg: dict, run_id: str) -> Path | None:
    rd = run_dir(cfg, run_id)
    return rd.parent.parent if rd else None


def latest_run(cfg: dict) -> Path | None:
    """最新一次成功运行的 raw 目录（跨输出根比较 mtime；只认带 run.json 的）。"""
    roots = {out_root(cfg)}
    roots |= {Path(e["outputs_root"]) for e in registry_load() if e.get("outputs_root")}
    cands = []
    for root in roots:
        raw = Path(root) / "raw"
        if not raw.is_dir():
            continue
        cands += [d for d in raw.iterdir() if d.is_dir() and (d / "run.json").is_file()]
    return max(cands, key=lambda d: d.stat().st_mtime) if cands else None
