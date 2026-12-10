# PDF Parsing Framework

面向专业科技文献的**多模态 PDF 解析与结构化数据提取**框架（可复用工作流封装）。
把 Test-1 项目中已验证的解析逻辑收拢为：**画像 → 路由 → 多引擎 → 融合 → 统一 IR → 质检**。

- 版本：`0.6.6`（2026-12-09）；0.1.0 首版见 2026-12-06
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

```powershell
# 1) 建环境（一次）：找 Python → 建 venv → 装依赖 → 探测 MinerU
powershell -ExecutionPolicy Bypass -File .\bootstrap.ps1
# 记下输出的解释器路径
$PY = "<bootstrap 输出的 python.exe>"

# 2) 冒烟（4 页文档，约 4 秒）
& $PY 04_Pipeline\parsing_orchestrator.py --docs 010

# 3) 看结果
#    07_Outputs/reports/<RUN>/quality.md   质量总表
#    07_Outputs/processed/DOC-010/ir.jsonl 统一 IR（下游唯一需要的文件）
```

完整操作手册（语料怎么放、四种跑法、产物含义、A/B/C 口径、故障排查）见 **`RUNBOOK.md`**。

> **看真实案例**：[`08_Cases/README.md`](08_Cases/README.md) 收录 6 个可对着 PDF 页码复现的案例
> （表头合并、图框上界、表头重建、扫描件边界、中文路径自举、Gold Standard 评测），
> 附 10 篇原始语料与 13 张核对图。上面那条命令已用案例语料实测 **PASS 12/12**。
> 想直接看**解析结果的最终样子**？看 [`08_Cases/output_samples/`](08_Cases/output_samples/)：
> 实跑生成的文本、表格（含修复后的合并表头）、图、公式样本，共 319 KB。

### 验证安装是否成功（发布冒烟测试）

```powershell
& $PY 06_Benchmark\smoke_test.py --pdf-dir <含 文献010.pdf / 文献013.pdf 的目录>
# 12 项断言：依赖 → 两篇端到端 → 元素数量 → DOC-010 表2/表3 的 colspan/rowspan
# 全 PASS 输出 "PASS 12/12"；退出码 0=通过，1=失败
```

仓库已附 **10 篇案例语料**（`08_Cases/raw_pdfs/`），可直接指过去：

```powershell
& $PY 06_Benchmark\smoke_test.py --pdf-dir 08_Cases\raw_pdfs
# 预期 PASS 12/12（已实测）
```

若不取案例语料，也可自备 `文献010.pdf` / `文献013.pdf` 放到同一目录。

---

## 二、目录结构

```
PDF_Parsing_Framework/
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
│   └── formula_parser/        编号锚定 + 截图
├── 04_Pipeline/
│   ├── document_classification.py
│   ├── parsing_orchestrator.py    ← 主入口
│   ├── result_fusion.py
│   └── provenance_manager.py
├── 05_Quality_Control/
│   ├── completeness_check.py
│   ├── table_validation.py
│   ├── image_validation.py
│   └── quality_report.py
├── 06_Benchmark/
│   ├── test_documents/manifest.csv   10 篇基准集
│   ├── ground_truth/                 规范 + 19 行标注 + 审核单模板
│   ├── evaluation_metrics.py         P/R/F1、CER、单元格准确率
│   └── benchmark_report.md           16/19 计入（3 条 unclear 豁免），P/R/F1=1.00，含边界说明
├── 07_Outputs/                       raw / processed / validated / reports
├── 08_Cases/                         ★ 6 个可复现案例 + 10 篇语料 + 13 张核对图 + 输出样本
│   ├── case_01..06_*.md              现象 → 根因 → 修复 → 验证 → 教训
│   ├── output_samples/               ★ 实跑产物样本：文本 / 表格 / 图 / 公式（先看这个）
│   ├── raw_pdfs/                     10 篇 PDF（版权见该目录 README）
│   └── review/                       蓝=表 / 绿=图 / 橙=公式 / 灰=丢弃候选
├── framework_core.py                 配置、ID、溯源、IR、几何工具
├── RUNBOOK.md                        ★ 操作手册（第一次用先看这个）
├── bootstrap.ps1                     一键建环境
├── requirements.txt                  必需依赖（可选见 requirements-optional.txt）
├── CHANGELOG.md                      版本与缺陷记录（D01–D31）
└── README.md
```

---

## 三、样例运行（v0.6.6 复核，2026-12-09）

同一次 run 覆盖五种典型文档：文字层双栏、文字层小样本、纯扫描件、劣质 OCR 层。

| 文献 | 类型 | 页 | 文本 | 表 | 图 | 公式 | 综合 | 说明 |
|---|---|---:|---:|---:|---:|---:|---|---|
| DOC-010 | complex（双栏小样本） | 4 | 290 | 3 | 5 | 0 | **A** | 表结构/表内容全 A（列切分 v0.6.0 修好） |
| DOC-013 | complex（含公式） | 4 | 269 | 2 | 3 | 7 | **A** | 公式按编号锚定，7 条 |
| DOC-004 | complex | 5 | 347 | 1 | 5 | 0 | C | 图注 6 条但只 5 张图（原文一处图注无图），非解析错误 |
| DOC-002 | scanned（72 页） | 72 | 2850 | 25 | 22 | 0 | **B** | 走 MinerU 出表；图号 22/22 |
| DOC-005 | text_layer（劣质 OCR 层） | 76 | 1784 | 14 | 36 | 0 | C | 上游 OCR 丢数字，表内容拉低；图 36/36 带编号 |

各 run 的 `quality.md` 在 `07_Outputs/reports/`，可逐项复核。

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

## 五、已知局限（v0.6.1 复核）

| 局限 | 状态 |
|---|---|
| 双栏阅读顺序未重排（只标记 `complex`） | 未解决（下游按 bbox 自行排序） |
| 表格 `colspan` / 纵向合并还原 | **已解决**（v0.6.6，输出 `cell_spans`） |
| 跨页续表只标记 `parent_id`/`page_span`，不拼接 | 未解决 |
| 跨页组图不拼接 | **已解决**（v0.5.2 `crosspage_merge.py`） |
| 公式多行会被拆成多条 | 未解决（按编号去重，文本可能不完整） |
| 图框上界吃正文（扫描件） | **已解决**（v0.6.6 `_trim_figure_top_text`） |
| 扫描件的表/图无结构模型 | **部分解决**：接 MinerU 后表格有结构，图区可收紧；复杂表仍不可靠 |
| 评测样本 | 19 行 gold standard（16 specific / 3 unclear 豁免）；16 个计入对象 P/R/F1=1.00，见 `06_Benchmark/benchmark_report.md` |

完整说明见 `01_Methodology/多引擎解析规范.md` 与 `质量评价规范.md`。

---

## 六、如何扩展

- **加引擎**：建 `03_Engines/<name>/parser.py` 实现 `parse_document(pdf,cfg,ctx,pages)`，在 `routing_rules.yaml` 注册，在 `多引擎解析规范.md` 记一行。
- **改规则**：只改 `routing_rules.yaml`，并在 `PDF分类与路由规范.md` 第三节追加实测样例。
- **改口径**：必须升 `PDF-R1A 规范` 版本（JSON），代码里不得出现第二套口径。
- **加标注**：把 `06_Benchmark/ground_truth/annotations_template.csv` 复制为 `annotations.csv` 并按同目录 `README.md` 的字段说明填写，再跑 `evaluation_metrics.py`。

---

## 七、许可与数据边界

- 许可：MIT（见 `LICENSE`）。框架代码可自由复用/修改/再分发，保留版权声明即可。
- **代码与数据许可分离**：框架代码是 MIT，但 `08_Cases/raw_pdfs/` 中的 10 篇 PDF **各有原始版权，不因收录而变为 MIT**。仅供复现本框架的解析行为，再分发前请自行确认授权（详见该目录 `README.md`）。
- 本框架只读 PDF，不修改原始文献；`08_Cases/raw_pdfs/` 是供复现的案例副本。
- 输出仅用于研究；引用数字时必须带 `run_id` 与样本边界（见 `08_Cases/case_06_gold_standard.md`）。
- 历史解析目录（`文献文本提取/`、`文献图片/`、`文献表格/`、`文献公式/`）**只作对照，不被读写**；其中的 OCR 缓存是外部依赖，新环境无需具备也能跑文字层 PDF。

---

## 八、版本与变更

当前版本 `0.6.6`。完整的版本历史、每个版本修掉的缺陷（D01–D31）与根因分析见 **`CHANGELOG.md`**。
