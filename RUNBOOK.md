# RUNBOOK —— 从一份 PDF 到可用的结构化数据

> 这份手册写给**第一次用的人**：照做即可跑通，不需要先读 `01_Methodology/`。
> 想理解"为什么这么设计"，再去读方法学。

- 适用版本：`0.7.0`
- 平台：Windows（PowerShell）；Linux/macOS 除 bootstrap 外命令通用
- 全流程只读原始 PDF，不修改、不复制

---

## 0. 三条命令的全局图

```
装环境(bootstrap) → 放语料 → 跑(orchestrator) → 看 reports/quality.md
```

一次运行产出三样东西：**原始证据**（raw）、**统一数据**（processed/ir.jsonl）、**质量报告**（reports）。
下游要用的只有 `ir.jsonl`，其余是"能查得回去"的证据。

---

## 1. 装环境（一次，约 5 分钟）

```powershell
cd <框架目录>            # 含 04_Pipeline 的那一层
powershell -ExecutionPolicy Bypass -File .\bootstrap.ps1
```

它会：找 Python（3.10+）→ 建独立 venv（优先复用 `<项目根上级>/_tools/env_pdf_r1a`，否则建在框架上级 `_envs/pdf_r1a`）→ 装 `requirements.txt`（pymupdf / PyYAML / Pillow）→ 探测 MinerU 是否可用。

**依赖全景（含实测版本、体积、缺失后果）见 `DEPENDENCIES.md`**：主流程只需 3 个包；
要出人工审核单再加 `requirements-tools.txt`（openpyxl）；MinerU / PaddleOCR 走独立环境，不进主 venv。

想放在别处或指定解释器：

```powershell
.\bootstrap.ps1 -EnvDir D:\envs\pdfparse
.\bootstrap.ps1 -Python "C:\Python313\python.exe"
```

装完记下输出的解释器路径，后面用 `$PY` 代替（路径按 bootstrap 实际输出填）：

```powershell
$PY = "<bootstrap 输出的 python.exe 绝对路径>"
```

> 中文路径也能用：bootstrap 已处理 `venv/ensurepip` 在中文目录下的假失败（见 CHANGELOG 66a6a8f）。
> 本机沙箱（WorkBuddy）里跑任何命令前先 `$env:CODEBUDDY_SAFE_DELETE_ENABLED="0"`；普通机器不需要。

### 装完先验证（强烈建议）

```powershell
& $PY 06_Benchmark\smoke_test.py --pdf-dir <含 文献010.pdf / 文献013.pdf 的目录>
```

12 项断言覆盖：依赖导入 → 两篇文档端到端 → 元素数量 → DOC-010 表2/表3 的 colspan/rowspan。
全 PASS 才说明这份环境/语料组合可信；退出码 0 通过、1 失败。语料不随框架发布，需自备。

---

## 2. 放语料（两种方式，选一种）

**方式 A：约定目录**（最省事）

```
<项目根>/
├── Original-literature/     ← PDF 放这里，命名 文献001.pdf / 文献002.pdf …
└── PDF_Parsing_Framework/   ← 框架目录
```

`02_Configuration/parser_config.yaml` 的 `paths.project_root: ..` 就是"框架的上一级"，无需改。

**方式 B：映射表**（语料在别处、命名不规范时用）

`mapping.csv`（两列即可，多余列忽略；相对路径按这份 CSV 所在目录解析）：

```csv
document_id,pdf_path
DOC-101,../../References/01.pdf
DOC-105,../../References/05.pdf
```

```powershell
& $PY 04_Pipeline\parsing_orchestrator.py --pdf-map .\mapping.csv
```

---

## 3. 跑（四种场景）

```powershell
# ① 单篇冒烟（先跑这个确认环境没问题）
& $PY 04_Pipeline\parsing_orchestrator.py --docs 010

# ② 批量（多篇）
& $PY 04_Pipeline\parsing_orchestrator.py --docs 004 010 013

# ③ 只跑某几页（试参、抽样复标）
& $PY 04_Pipeline\parsing_orchestrator.py --docs 002 --pages 1 2 3

# ④ 扫描件 + 表格增强（需要 MinerU，见 §6）
& $PY 04_Pipeline\parsing_orchestrator.py --docs 002 --mineru
```

常用附加参数：

| 参数 | 用途 |
|---|---|
| `--ocr` | 对**没有文字层**的页面调用外部 PaddleOCR（`environments.ocr` 已指向 `_tools\paddleocr`，模型在 `D:\CSU\paddle_models`） |
| `--corrections` | 额外产出表格校对表 `processed/<DOC>/corrections.csv`（表头重复/数字错序/空单元格/OCR 拼写候选） |
| `--outputs-root <dir>` | 产物写到别处（做验证工作区、避免污染主输出时用） |
| `--run-id <名字>` | 指定运行名，便于对照 |
| `--engines layout,text,table,figure,formula` | 覆盖路由，只跑其中几个引擎 |
| `--no-fuse` / `--no-report` | 只解析不融合 / 不生成报告（调试用） |
| `--export` | 额外产出交付视图 `08_Deliverables/<RUN>/`（正文 txt / 表 csv / 图·公式截图 / 逐页可视化） |
| `--export-dir <dir>` | 交付视图写到别处（绝对路径，或相对框架目录） |

只做画像（不解析，10 秒看一篇文档"是什么类型"）：

```powershell
& $PY 04_Pipeline\document_classification.py --docs 005 019
```

---

## 4. 看产物

```
07_Outputs/
├── raw/<RUN-ID>/<DOC>/
│   ├── doc_profile.json     画像：类型、页数、文字层质量、双栏判定
│   ├── text.jsonl           文本块（带 bbox）
│   ├── tables.jsonl         表格候选（含未入选的低分候选）
│   ├── figures.jsonl        图区
│   ├── formulas.jsonl       公式
│   └── quality.json         单篇质检原始数据
├── processed/<DOC>/
│   ├── ir.jsonl             ★ 唯一需要给下游的文件（一行一个元素）
│   ├── ir_report.json       计数、去重说明、schema 校验结果
│   ├── corrections.csv      校对表（--corrections 时）
│   └── tables/*.csv         每张表一个 CSV（人眼核对最快）
└── reports/<RUN-ID>/quality.md   ★ 先看这个
```

## 4.5 交付视图（给人看的那一层）

`07_Outputs/` 是证据库（raw / processed / reports / cache），排查用；**要读、要给同事看**，用这一层：

```powershell
& $PY 04_Pipeline\export_view.py --run <RUN-ID>            # --run 留空 = 最新一次成功运行
& $PY 04_Pipeline\parsing_orchestrator.py --docs 024 --export   # 解析完顺带导出
```

```
08_Deliverables/<RUN>/<DOC-xxx>/
├── 00_文档信息.md      来源、页数、元素计数、图表质量分布
├── 01_正文.txt         按页分段；每页末尾列该页的表/图/公式及对应文件名
├── 02_表格/<ID>.csv    每表一个 CSV；_清单.csv 是索引
├── 03_图片/<ID>.png    300dpi 裁切；_清单.csv 带图号与题注
├── 04_公式/<ID>.png    公式截图；_清单.csv
└── 05_页面/p001.png    整页叠加图（蓝=表 绿=图 橙=公式），核对"框得准不准"就看这个
```

位置由 `paths.deliverable_dir` 决定（默认 `08_Deliverables`，相对框架目录）。
整层可删可重建；坐标、文件哈希、run_id 仍在 IR 里，**不要把它当数据源**，
引用数字请回到 `processed/ir.jsonl`。

**先看 `reports/<RUN>/quality.md`**：一张总表 + 问题清单，30 秒判断这批能不能用。

## 4.54 怎么读质量报告（quality.md）

每篇一节，先看"综合"和"结论"，再看"维度表"里**哪一维拉低了等级**，最后按"待处理"表的
`建议动作` + `对应文件` 逐条核对。三个要点：

1. **综合 = 各维度最差的一档**，所以"表结构 A + 内容 C"综合就是 C，不会因为结构对而报 A；
2. **B 不是错误**：B 表示"能用，但某项没达到 A 的门槛"，报告会把差多少写出来（info 行），不必处理；
3. 报告只判"提取结果自洽"；**图框是否框住正文、公式是否截多行**要看 `06_Benchmark/audit_crops.py` 的输出，
   两者互补。

评级口径（与代码一致）：

| 维度 | A | B | C | D |
|---|---|---|---|---|
| 完整性 | 覆盖率≥95% 且无 warn | 有 warn（题注多于提取） | 有 error（全篇无文本） | — |
| 表格·结构 | 无异常 + 填充≥80% + 数字比≥20% | 轻微异常或未达 A 的门槛 | 行宽不一致或填充<50% | 表文件缺失 |
| 表格·内容 | 填充≥90% + 表头不重复 + 均长≤18 + 数字比≥20% | 填充≥70% 且均长≤24 | 填充≥50% | 填充<50% |
| 图 | 无异常 | — | 1 项异常 | ≥2 项异常 |

## 4.55 交付前自检（每次改完裁切逻辑必跑）

```
env_pdf_r1a\Scripts\python.exe 06_Benchmark\audit_crops.py --run <RUN-ID>
# 或在入口脚本上加 -Audit，解析完自动跑
```
判据：图框过小(<40pt)、图框与单栏正文重叠>15%、公式多行带、公式过窄、表填充率<50%。
有 error 时退出码 1。**已知历史案例**（改裁切前后各跑一次对比）：

| 案例 | 症状 | 现状 |
|---|---|---|
| DOC-008 p1 | 拼接图顶部 180 刻度被切 / 遮罩把图涂白 | 已修（D58/D61），776×586 |
| DOC-002 p3 | 右栏参考文献整列被框进图 | 已修（D59/D60），1097×1970 |
| DOC-007 p10 (14) | 分式只截中间一行 | 已知限制，候选被输出级校验拒绝 |
| DOC-007 p3 (1) | 曾截成 (2) | 已修（按预期行重叠选带） |

## 4.6 产物不在默认目录时，下游怎么找（注册表）

`--outputs-root` 会把 raw/processed/reports 写到任意目录。为了让下游不必手工改路径，
每次运行都在**框架目录**下记一条 `outputs_registry.json`（run_id → 输出根）。于是：

```powershell
# 全部按 run_id 自动定位，不需要知道产物在哪
& $PY 04_Pipeline\export_view.py       --run <RUN-ID>
& $PY 04_Pipeline\result_fusion.py     --run <RUN-ID>
& $PY 06_Benchmark\make_draft_gt.py    --run <RUN-ID> --docs DOC-010
& $PY 06_Benchmark\evaluation_metrics.py --gt 06_Benchmark\ground_truth\annotations.csv --pred <RUN-ID>
```

`--run` / `--pred` 留空或给目录时行为不变；给了**不是现存路径的字符串**就当作 run_id，
先查配置的输出根，再查注册表。注册表条目会校验目录存在性，删掉目录后自动失效，不会指错。

`ir.jsonl` 每条记录的公共字段：

| 字段 | 含义 |
|---|---|
| `element_id` | `DOC-101-P005-TB01` = 文档-页-类型-序号，全局唯一 |
| `element_type` | text / table / figure / formula |
| `bounding_box` | PDF 坐标（pt），图区可据此重裁 |
| `extraction_run_id` / `source_file_hash` | 溯源：哪个 run、哪份文件（引用数字必须带上） |
| `quality_status` | A/B/C，见 §5 |
| `channel` | 出自哪条通道（`caption_grid`/`ruled`/`mineru_source`…），排查时看这个 |
| `cells` / `n_rows` / `n_cols` | 表格网格；`header_rows` 是表头行数，`cells_raw` 是合并前网格 |
| `image_path` | 图的 PNG（300dpi） |

---

## 5. 判好坏：A/B/C 是什么意思

| 对象 | A | B | C / D |
|---|---|---|---|
| **表结构** | 无任何 issue，且填充 ≥0.8、数字比 ≥0.2 | 有 issue 但填充 ≥0.5 且行宽一致 | C：填充 <0.5 或行宽不一致 |
| **表内容** | 填充 ≥0.9、表头无重复、平均单元格 ≤18 字、数字比 ≥0.2 | 填充 ≥0.7 且平均单元格 ≤24 字 | C：填充 ≥0.5；D：填充 <0.5 |
| **图** | 文件可读、尺寸正常、**墨迹 ≥0.1%** | —（图不分 B） | C：1 项异常；D：≥2 项异常（缺文件/近空白/细长条/无 bbox） |
| **综合** | **各项中最差的一档** | | |

> 图用"墨迹比例"而不是"白像素比例"判空白：线稿本身白底 98%，按白像素判会全部误杀。

三条自检（比看分数更可靠）：

1. **表**：打开 `processed/<DOC>/tables/*.csv`，与原文逐行比前 3 行和最后 1 行。
2. **图**：打开 `04_visual_check/` 或 `image_path` 里的 PNG，看有没有裁掉坐标轴/编号。
3. **文本**：`quality.md` 的"文本覆盖率"接近 100% 才说明没丢页；明显偏低通常是扫描件无文字层（该走 OCR/MinerU）。

`quality_status` 是**内部一致性评级，不是准确率**——没有人工标注（gold standard）之前，别把它当精度对外报。

---

## 6. 可选：MinerU（扫描件表格只能靠它）

适用：PDF 是扫描图（`doc_profile.json` 里 `doc_type = scanned` 或文字层数字大量丢失）。

1. 独立环境装 MinerU 2.7.6（不装进本框架的 venv）；
2. 写一个启动器 `run_mineru.bat`，接受 `-Path <pdf> -Out <dir> -Method <ocr|auto> -Lang <ch|en>`；
3. 放到约定位置（`<项目根上级>/_tools/mineru/run_mineru.bat`，本机已就位）或填写配置：

```yaml
engines:
  mineru:
    enabled: true
    launcher: auto        # 或写死 .bat 路径
```

4. 运行时加 `--mineru`。结果按**页级指纹**缓存到 `07_Outputs/cache/mineru/`：第二次跑全命中是秒级，缺几页只跑几页。

没有 MinerU 也能跑，只是扫描件的表格只能出文字网格、编号可能缺失。

---

## 7. 故障排查（症状 → 原因 → 处置）

| 症状 | 最可能的原因 | 处置 |
|---|---|---|
| `ModuleNotFoundError: pymupdf` | 用了系统 Python 而不是 venv | 用 `bootstrap.ps1` 输出的解释器路径 |
| 表数 = 0，但原文有表 | 无表题 + 无框线的三线表 | 看 `raw/.../tables.jsonl` 有没有低分候选；必要时调 `engines.table.min_score`（默认 35） |
| 表格列错位/列数不对 | 表头分行排版或列距过窄 | 先看 `channel`：`ruled` 走框线、`caption_grid` 走投影；把该页 PNG 与 CSV 对照后调 `min_col_w`/`merge_w`（见 `grid.py` 顶部说明） |
| 图区把页眉/正文框进来 | 图注判定过宽 | 看 `doc_profile.json` 的双栏判定；调 `figure.padding_pt` |
| 图全是"近空白" | 该页是纯矢量化线稿或裁错 | 看 PNG 实际内容；`image_validation` 用墨迹比而非白像素比 |
| 扫描件文本为空 | 无文字层 | 加 `--mineru`，或配 `engines.ocr` 走外部 OCR |
| `PermissionError [WinError 5]` 建目录失败 | 输出目录在**桌面/文档/用户目录/系统盘根**，本机策略拒绝该解释器写入（实测：venv python 只能写工作区内目录，连 `D:\` 根都失败） | 换到工作区内目录（如 `<项目根>\输出`）；`run_pdf.ps1` 已用解析器自身解释器做写入预检，会提示并回退 |
| 报告里"文档数 0 / 问题清单 无" | 所有文档都解析失败（最常见是输出目录不可写） | 看每篇的 `error`；0.7.6 起这种情况不再生成报告 |
| `FileNotFoundError [WinError 3]` 建目录失败 | 同上，父级不可写导致的连锁报错（真正原因是 WinError 5） | 同上 |
| 中文变乱码 | 配置/CSV 不是 UTF-8 | 全部文件用 UTF-8（CSV 用 `utf-8-sig`） |

**调试顺序**：`doc_profile.json`（是什么文档）→ `raw/tables.jsonl`（候选有哪些、分数多少）→ `quality.md`（哪项拉低）→ CSV/PNG 目视核对。

---

## 8. 复用到别的项目（清单）

把框架当作一个**可搬移的目录**，只需三步：

1. 复制 `PDF_Parsing_Framework/` 到新项目；
2. 把 PDF 放进 `<新项目>/Original-literature/`（或写 `mapping.csv`）；
3. 跑一次 `bootstrap.ps1`，再跑 `--docs <编号>`。

需要改的只有 `02_Configuration/parser_config.yaml` 里的 `paths`（若目录结构与约定不同）。
**不要改代码里的阈值**——阈值一律在 yaml，改了要记到 `CHANGELOG.md`。

新增一类文档（例如专利、标准）时：

- 先跑 `document_classification.py` 看画像，再在 `routing_rules.yaml` 加一条规则；
- 用 3–5 篇做小样本，确认 `quality.md` 的图表计数与原文一致，再批量。

---

## 9. 这份框架不做什么

- 不做术语抽取、属性归一、知识图谱——只到"结构化元素"这一层；
- 不训练/微调 OCR 或版面模型；
- 不改写原始 PDF，不覆盖历史解析目录；
- 没有 gold standard 之前，不对外报 P/R/F1 或"准确率"。

方法学与取舍理由：`01_Methodology/`（5 份）；版本与缺陷记录：`CHANGELOG.md`。
