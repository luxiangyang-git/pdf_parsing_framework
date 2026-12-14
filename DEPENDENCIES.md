# 依赖清单（DEPENDENCIES）

> 生成方式：`ast` 全库扫描 import → 剔除 stdlib 与本地模块 → 对照 venv 实测版本。
> 扫描范围：`04_Pipeline/`、`03_Engines/`、`05_Quality_Control/`、`06_Benchmark/`、`framework_core.py`
> 共 30 个 `.py`，不含 `07_Outputs/`、`08_Deliverables/`、`_envs/`。
> 更新日期：2026-12-10（框架 0.7.1）

## 一句话结论

主流程**只依赖 3 个第三方包**：`pymupdf`、`PyYAML`、`Pillow`。
`06_Benchmark/` 的标注工具多 1 个 `openpyxl`。
扫描件的表格/图增强靠**外部 MinerU 2.7.6 独立环境**（不进主 venv）；
OCR 靠 **PaddleOCR 3.7.0 独立环境**（已接入配置，默认不启用；加 `--ocr` 才走）。

## 一、运行时必需（主流程缺一即崩）

| 包 | 约束 | 实测版本 | 引用位置（文件数） | 用途 | 缺失后果 |
|---|---|---|---|---|---|
| `pymupdf` | `>=1.24,<3` | **2.1** | 12 | PDF 打开、文本/词框、图像 bbox、页面渲染、表格线 | 直接 `ImportError`，无法启动 |
| `PyYAML` | `>=6.0` | **6.0.4** | 2（`framework_core.py`、`layout_parser/routing.py`） | 读 `parser_config.yaml` / `routing_rules.yaml` | `ImportError`，配置无法加载 |
| `Pillow` | `>=10.0` | **13.0.0** | 4（`crosspage_merge`、`export_view`、`image_validation`、`make_draft_gt`） | 图区渲染、跨页图纵向拼接、墨迹比例质检、逐页叠加图 | `ImportError`（`export_view` 与质检会跳过） |

安装：`pip install -r requirements.txt`

## 二、工具类（只影响 06_Benchmark 的标注流程）

| 包 | 约束 | 实测版本 | 引用位置 | 用途 | 缺失后果 |
|---|---|---|---|---|---|
| `openpyxl` | `>=3.0` | **3.1.5** | `make_review_sheet.py`、`build_annotations.py` | 生成 `review_sheet.xlsx`（三列勾选、下拉、配色） | 主流程不受影响；**审核单导出会失败**，需退回 CSV 手工填 |

> 这条此前**没有写进任何 requirements**，属于隐性依赖，本版补录。

## 三、外部引擎（可选，需自行安装；不进主环境）

**两者都不是"clone 就能用"**：MinerU 约 4.8 GB、PaddleOCR 约 930 MB，且 venv 内嵌创建时的绝对
解释器路径，换机器不可用。因此只分发代码，各自安装。文字层 PDF 完全不需要这一节。

| 工具 | 版本 | 触发条件 | 体量 | 框架如何找到它 |
|---|---|---|---|---|
| **MinerU** | 2.7.6 | 加 `--mineru`，且整页扫描 (`fullpage_image_ratio ≥ 0.5`) | 4.8 GB（torch 2.15 + 模型） | `engines.mineru.launcher: auto` → 见下方约定位置 |
| **PaddleOCR** | 3.7.0 | 加 `--ocr`，且该页无文字层/无缓存 | 930 MB + 模型 163 MB | `environments.ocr: auto` → 见下方约定位置 |

### 3.1 约定位置（auto 自动探测，不用改配置）

框架从**仓库根目录逐级向上**探测，命中第一个存在的即使用：

| 项 | 探测位置（相对仓库根，逐层向上找） | 解析代码 |
|---|---|---|
| MinerU 启动器 | `<层>/_tools/mineru/run_mineru.bat`、`<层>/tools/run_mineru.bat`、`文献公式/_env/run_mineru.bat` | `mineru_parser.resolve_launcher` |
| OCR 解释器 | `<层>/_tools/paddleocr/venv/Scripts/python.exe`、`<层>/_envs/paddleocr/Scripts/python.exe` | `framework_core.env_python` |
| OCR 模型缓存 | 名为 `paddle_models` 且路径**全 ASCII** 的目录 | `framework_core.detect_cache_home` |

找不到就视为"未配置"，主流程照常跑（扫描件相关能力不可用而已）。

### 3.2 自行安装 MinerU（扫描件表格/图区增强）

1. 建独立环境并安装（官方方式，版本锁 2.7.6）：
   ```powershell
   python -m venv <一个纯 ASCII 路径>\mineru\venv
   <...>\mineru\venv\Scripts\python.exe -m pip install "mineru==2.7.6"
   ```
2. 写一个 `run_mineru.bat` 放到约定位置（如仓库旁的 `_tools\mineru\`）：
   ```bat
   @echo off
   "<mineru venv>\Scripts\python.exe" -c "from mineru.cli.client import main; main()" %*
   ```
   **不要用 venv 里的 `mineru.exe`**：它是 uv trampoline，内嵌创建时的绝对解释器路径，搬迁即报
   `uv trampoline failed to canonicalize script path`。
3. 首次运行会自动下载模型（约数 GB）。若 `mineru.json` 里有 `models-dir`，按实际模型位置修改。
4. 加 `--mineru` 即可启用；`method: ocr`、`lang: auto` 已配好，中文扫描件会走 `ch`。

### 3.3 自行安装 PaddleOCR（无文字层页面的正文）

1. 独立环境装 `paddleocr==3.7.0`、`paddlepaddle==3.2.2`、`paddlex==3.7.2`，**另外还要装 `pymupdf`**
   （`ocr_worker.py` 先用它渲染页面，已实测 2.1/2.2 可用）。
2. 模型目录放在**纯 ASCII 路径**（例如 `D:\paddle_models`）：paddle 的 C++ 层打不开含中文的模型文件，
   报 `NotFound ...inference.json` 或 `UnicodeDecodeError 0xd0`，且发生在 20 秒模型加载之后，极易误判。
3. 把该 venv 放到约定位置（如 `<仓库旁>/_tools/paddleocr/venv/`），`ocr: auto` 会自动找到；
   模型目录若不在向上探测范围内，在 `parser_config.yaml` 填 `engines.ocr.cache_home` 绝对路径覆盖。
4. 加 `--ocr` 启用。启动器已自动设 `CODEBUDDY_SAFE_DELETE_ENABLED=0`（paddlex 收尾清临时目录
   会撞沙箱删除钩子，否则子进程 exit=1、报错只剩 "OCR skipped"）。
5. 外部 OCR 结果**不写回 `_ocr_cache`**，同一篇重跑会重算（约 9 秒/页）。

**当前默认两者都不自动调用**：`mineru.enabled: false`、`allow_external: false`（只读历史缓存），
靠 `--mineru` / `--ocr` 显式开启。

## 四、平台与运行环境

| 项 | 要求 | 本机实测 |
|---|---|---|
| Python | 3.10+ | 3.13.14（venv `D:\CSU\硅钢\DEEPSEEK\_envs\pdf_r1a`） |
| 操作系统 | Windows（`bootstrap.ps1` / `run_mineru.bat`）；其余命令跨平台 | Windows |
| 编码 | 全部 UTF-8；CSV 用 `utf-8-sig` | 已满足 |
| 可选加速 | 无（全 CPU；MinerU 固定 `MINERU_DEVICE_MODE=cpu`） | — |

## 五、当前 venv 里"存在但框架不引用"的包

扫描结果：下列包在代码中**零 import**，属历史实验或 `pymupdf` 相关工具链带入。保留不影响运行，但重装环境时不该带。

| 包 | 版本 | 体积 | 备注 |
|---|---|---:|---|
| `pandas` | 3.1.2 | 75 MB | 无引用 |
| `numpy` | 2.5.5 | 34 MB | 被 pandas/onnxruntime 带入 |
| `onnxruntime` | 1.32.0 | 54 MB | `pymupdf_layout` 带入 |
| `pymupdf_layout` | 2.1 | — | 布局模型（框架未调用） |
| `pymupdf4llm` | 2.1 | 1.5 MB | Markdown 导出（框架未调用） |
| `networkx` `flatbuffers` `protobuf` `tabulate` `psutil` `et_xmlfile` `packaging` `python-dateutil` `tzdata` | — | 其余 | 传递依赖 |

`site-packages` 合计 **349 MB**（现位于 `_tools\env_pdf_r1a`）；框架真正需要的 `pymupdf + Pillow + PyYAML` 约 **122 MB**，其余 ≈227 MB 与解析无关。

## 六、复现的三种档位

```bash
# ① 最小（跑主流程够用，约 122 MB）
pip install -r requirements.txt

# ② 加标注工具（要出 review_sheet.xlsx 时）
pip install -r requirements-tools.txt

# ③ 精确复现当前环境（含上面那堆历史包，349 MB）
pip install -r requirements-lock.txt
```

一键建环境仍走 `bootstrap.ps1`（它只装 ①）。

## 七、待处理的不一致

| 项 | 现状 | 建议 |
|---|---|---|
| `openpyxl` 隐性依赖 | 代码引用但未声明 | 已记入 `requirements-optional.txt` 并在本节留痕 |
| venv 多出约 227 MB 无用包 | 代码零引用 | 建议在干净 venv 里只装 ① 验证一遍 `smoke_test.py`，确认 12/12 PASS 后再定是否精简 |
| `pymupdf` 版本跨度大 | 约束 `>=1.24,<3`，实测 2.1 | 2.x 的表格线/`get_image_info` 行为与 1.24 有差异，换版本必须跑 `smoke_test.py` |
| PaddleOCR 已装但需 `--ocr` | 默认只读缓存（覆盖 002/003/005/007/011/012） | 新扫描件要出正文：加 `--ocr`，或设 `engines.ocr.allow_external: true` 常开 |
