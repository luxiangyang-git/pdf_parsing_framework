# PDF Parsing Framework

面向专业科技文献的**多模态 PDF 解析与结构化数据提取**框架（可复用工作流封装）。
把 Test-1 项目中已验证的解析逻辑收拢为：**画像 → 路由 → 多引擎 → 融合 → 统一 IR → 质检**。

- 版本：`0.7.14`（2026-12-14）；0.1.0 首版见 2026-12-06
- 规范：`PDF-R1A 数据规范 v1.0.0`
- 环境：独立 venv（Python 3.10+，PyMuPDF / PyYAML / Pillow，不继承系统包）；用 `bootstrap.ps1` 一键建
- 范围：**只做 PDF 解析**，不做术语/属性/知识图谱；不修改任何历史解析目录
- 许可：MIT（见 `LICENSE`）；引用或再分发保留版权声明即可

### 能力边界（先读这段，避免误期待）

| 文档类型 | 开箱可用 | 说明 |
|---|---|---|
| **有文字层的 PDF**（含双栏、劣质 OCR 层） | ✅ | 只需 `bootstrap.ps1` + 三个 pip 依赖，实测 DOC-010/013 等 |
| **纯扫描件** | ⚠️ | 文本/图区可出；**表格内容依赖外部 MinerU**，框架内无 OCR/表格模型 |
| 复杂扫描件表格 | ❌ | MinerU 网格可能并格/串行；首轮标注中 3 条存疑源于此，非框架可修 |

一句话：**这不是"接上就能读所有 PDF"的万能解析器**。扫描件表格的质量上限由 MinerU 决定。

---

## 一、快速开始

**刚 clone、没装任何环境？先看 [`QUICKSTART.md`](QUICKSTART.md)** —— 两次双击（一键安装 → 解析PDF），
不需要改配置，文字层 PDF 开箱可用。

命令行方式：

```powershell
# 1) 建环境（一次）：找 Python → 建 venv → 装依赖 → 探测可选工具
#    默认建在仓库旁的 ..\_envs\pdf_r1a（bootstrap 会打印实际路径）
powershell -ExecutionPolicy Bypass -File .\bootstrap.ps1

# 2) 冒烟（4 页文档，约 4 秒）；把 $PY 换成上一步输出的解释器路径
$PY = "..\_envs\pdf_r1a\Scripts\python.exe"
& $PY 06_Benchmark\smoke_test.py --pdf-dir "D:\你的语料目录"
# 全 PASS 输出 PASS 12/12

# 3) 解析：双击「解析PDF.bat」，或命令行
powershell -ExecutionPolicy Bypass -File .\run_pdf.ps1 -NoDialog -Files @("D:\path\文献010.pdf")

# 4) 看结果
#    08_Deliverables/运行ID/          给人看：正文txt / 表csv+xlsx / 图·公式截图 / 逐页图
#    07_Outputs/reports/运行ID/quality.md   质量总表（A/B/C/D + 待办 + 抽检建议）
```

完整操作手册（语料怎么放、四种跑法、产物含义、**质量报告怎么读（A/B/C/D 口径）**、故障排查）见 **`RUNBOOK.md`**。

### 验证安装是否成功（发布冒烟测试）

```powershell
& $PY 06_Benchmark\smoke_test.py --pdf-dir "D:\语料\含文献010与013的目录"
# 12 项断言：依赖 → 两篇端到端 → 元素数量 → DOC-010 表2/表3 的 colspan/rowspan
# 全 PASS 输出 "PASS 12/12"；退出码 0=通过，1=失败
```

语料不随框架发布，需自备两篇 PDF 并放到同一目录；`--pdf-dir` 指过去即可。

---

## 二、目录结构

```
.（仓库根目录即框架根目录，本页文件均在此层）/
├── 01_Methodology/            方法学 5 份（先跑通 RUNBOOK，再读这里）
│   ├── 技术路线说明.md
│   ├── PDF分类与路由规范.md
│   ├── 多引擎解析规范.md
│   ├── 数据标准规范.md
│   └── 质量评价规范.md
├── 02_Configuration/
│   ├── parser_config.yaml     参数（路径/DPI/阈值/环境）
│   ├── routing_rules.yaml     路由规则（可改，不写死代码）
│   └── schema.json            IR 的 JSON Schema
├── 03_Engines/
│   ├── layout_parser/         画像 + 图区（profile.py / routing.py / figures.py）
│   ├── text_parser/           PyMuPDF 文本块
│   ├── table_parser/          四层候选（ruled / cell_grid / text_cluster / caption_grid）
│   │   └── grid.py            无框线表的列切分（全局竖向投影）
│   ├── ocr_parser/            历史缓存 + 可选外部 OCR（ocr_worker.py）
│   ├── mineru_parser/         MinerU 适配（扫描件表格/正文外挂，默认关闭）
│   └── formula_parser/        编号锚定 + 行带收边 + 分式区域补框（parser.py）
├── 04_Pipeline/
│   ├── document_classification.py
│   ├── parsing_orchestrator.py    ← 主入口
│   ├── result_fusion.py
│   ├── export_view.py             交付视图（08_Deliverables 的生成者；表导出 CSV + XLSX）
│   ├── crosspage_merge.py         跨页组图拼接
│   └── provenance_manager.py
├── 05_Quality_Control/
│   ├── completeness_check.py
│   ├── table_validation.py
│   ├── image_validation.py
│   ├── make_corrections.py
│   └── quality_report.py          质量报告（A/B/C/D 口径 + 待办 + 抽检建议）
├── 06_Benchmark/
│   ├── test_documents/manifest.csv   基准集清单
│   ├── ground_truth/                 标注规范 + 模板 + 标注样本（annotations.csv 19 行）
│   ├── evaluation_metrics.py         P/R/F1、CER、单元格准确率
│   ├── audit_crops.py                ★ 交付前自检（图框过小/含正文、公式多行、表填充率）
│   ├── smoke_test.py                 发布冒烟测试（12 项断言）
│   └── benchmark_report.md           当前状态：no_ground_truth
├── 07_Outputs/                       raw / processed / validated / reports（运行产物，不入库）
├── 08_Cases/                         案例库（6 个 case + output_samples/review；raw_pdfs 不入库）
├── .github/workflows/smoke-test.yml  CI：每次 push 跑冒烟
├── framework_core.py                 配置、ID、溯源、IR、几何工具
├── QUICKSTART.md                     ★ 第一次用：两次双击跑起来
├── DEPENDENCIES.md                   依赖清单与版本锁（含 MinerU / PaddleOCR 自行安装）
├── RUNBOOK.md                        ★ 操作手册（第一次用先看这个）
├── 一键安装.bat                       双击：建 venv + 装依赖
├── 解析PDF.bat                        双击：选 PDF → 解析
├── run_pdf.ps1                        上面两个 bat 的实际逻辑（可移植，路径自动探测）
├── bootstrap.ps1                     一键建环境（命令行版）
├── .gitignore                        运行产物 / 原始 PDF / 缓存 不入库
├── requirements.txt                  必需依赖（可选见 requirements-optional.txt，锁版本见 requirements-lock.txt）
├── CHANGELOG.md                      版本与缺陷记录（D01–D66）
└── README.md
```

**上面是 GitHub 仓库里实际存在的文件。** 下面这些是**运行时才生成、不入库**的目录，
所以你在仓库页面看不到它们，不要以为漏了：

| 目录 | 何时生成 | 内容 |
|---|---|---|
| `08_Deliverables/<运行号>/` | 解析时（`--export`） | 每篇一文件夹：正文 txt、表 csv/xlsx、图与公式截图、逐页图 |
| `07_Outputs/<raw,processed,reports>/` | 解析时 | IR、证据库、质量报告 |
| `_envs/pdf_r1a/` 或 `../_envs/pdf_r1a/` | 跑「一键安装.bat」时 | Python 虚拟环境（放仓库外/内均可，自动探测） |
| `_runs/` | 解析时 | 每次运行的 `mapping.csv` |

---

## 三、样例运行（历史基线 v0.6.6 复核，2026-12-09）

同一次 run 覆盖五种典型文档：文字层双栏、文字层小样本、纯扫描件、劣质 OCR 层。

| 文献 | 类型 | 页 | 文本 | 表 | 图 | 公式 | 综合 | 说明 |
|---|---|---:|---:|---:|---:|---:|---|---|
| DOC-010 | complex（双栏小样本） | 4 | 290 | 3 | 5 | 0 | **A** | 表结构/表内容全 A（列切分 v0.6.0 修好） |
| DOC-013 | complex（含公式） | 4 | 269 | 2 | 3 | 7 | **A** | 公式按编号锚定，7 条 |
| DOC-004 | complex | 5 | 347 | 1 | 5 | 0 | C | 图注 6 条但只 5 张图（原文一处图注无图），非解析错误 |
| DOC-002 | scanned（72 页） | 72 | 2850 | 25 | 22 | 0 | **B** | 走 MinerU 出表；图号 22/22 |
| DOC-005 | text_layer（劣质 OCR 层） | 76 | 1784 | 14 | 36 | 0 | C | 上游 OCR 丢数字，表内容拉低；图 36/36 带编号 |

各 run 的 `quality.md` 在 `07_Outputs/reports/`，可逐项复核。
v0.7.13 的最新交付（`DROP-20261213-170200`，5 篇 / 54 页）已按此口径重跑；改动明细见 `CHANGELOG.md`，
交付前自检（`audit_crops.py`）与质量报告读法见 `RUNBOOK.md` §4.54–§4.55。

---

## 四、设计取舍

| 取舍 | 理由 |
|---|---|
| 引擎只产 IR，不写交付目录 | 避免"哪次运行覆盖了哪批结果"不可查 |
| 所有 ID 从 R1A 规范来 | 与历史产物可对照、可映射 |
| 阈值全部进 YAML | 调参不碰代码，改动可追溯 |
| 不引入 pdfplumber/GROBID | 历史 0 处引用，无证据有效 |
| OCR/MinerU 独立环境且默认关闭 | 避免"可选工具变成隐式依赖" |
| 无 GT 不报准确率 | 防止把内部一致性当正确性 |

---

## 五、已知局限（v0.7.13 复核）

| 局限 | 状态 |
|---|---|
| 双栏阅读顺序未重排（只标记 `complex`） | 未解决（下游按 bbox 自行排序） |
| 表格 `colspan` / 纵向合并还原 | **已解决**（v0.6.6，输出 `cell_spans`） |
| 跨页续表只标记 `parent_id`/`page_span`，不拼接 | 未解决 |
| 跨页组图不拼接 | **已解决**（v0.5.2 `crosspage_merge.py`） |
| 公式多行被拆条 / 错行 / 漏号 | **已解决**（v0.7.13 编号锚定 + 同 y0 碎片合并 + 行带收边） |
| 图框上界吃正文（扫描件） | **已解决**（v0.6.6 `_trim_figure_top_text`） |
| 扫描件的表/图无结构模型 | **部分解决**：接 MinerU 后表格有结构，图区可收紧；复杂表仍不可靠 |
| 评测样本 | 已有 19 行 gold standard（13 通过 / 6 存疑）；见 `06_Benchmark/benchmark_report.md` |

完整说明见 `01_Methodology/多引擎解析规范.md` 与 `质量评价规范.md`。

---

## 六、如何扩展

- **加引擎**：建 `03_Engines/引擎名/parser.py` 实现 `parse_document(pdf,cfg,ctx,pages)`，在 `routing_rules.yaml` 注册，在 `多引擎解析规范.md` 记一行。
- **改规则**：只改 `routing_rules.yaml`，并在 `PDF分类与路由规范.md` 第三节追加实测样例。
- **改口径**：必须升 `PDF-R1A 规范` 版本（JSON），代码里不得出现第二套口径。
- **加标注**：把 `06_Benchmark/ground_truth/annotations_template.csv` 复制为 `annotations.csv` 并按同目录 `README.md` 的字段说明填写，再跑 `evaluation_metrics.py`。

---

## 七、许可与数据边界

- 许可：MIT（见 `LICENSE`）。框架代码可自由复用/修改/再分发，保留版权声明即可。
- 本框架只读 `Original-literature/` 下的 PDF；不复制、不修改原始文献。
- **语料不随框架发布**：`Original-literature/` 中的 PDF 有各自版权，需使用者自行准备并遵守其授权。
- 输出仅用于研究；引用数字时必须带 `run_id`。
- 历史解析目录（`文献文本提取/`、`文献图片/`、`文献表格/`、`文献公式/`）**只作对照，不被读写**；其中的 OCR 缓存是外部依赖，新环境无需具备也能跑文字层 PDF。

---

## 八、版本与变更

当前版本 `0.7.14`（2026-12-14）。完整的版本历史、每个版本修掉的缺陷（D01–D66）与根因分析见 **`CHANGELOG.md`**。
