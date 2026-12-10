# Ground Truth 标注说明（19 行已审：16 specific / 3 unclear）

> 本目录的 19 行草稿已由人工逐条审核：`annotations.csv` 中 16 行 `specific`、3 行 `unclear`。
> v0.6.6 修复的 3 条已按实跑 IR 回填并改回 `specific`（2026-12-10，见 `benchmark_report.md`）。
> 双人一致性 κ 尚未测；对外发表仍需双人独立标注。

## 一、标注范围（与 test_documents/manifest.csv 对齐）

| 对象 | 每篇标注量 | 说明 |
|---|---|---|
| 文本 | 3 页（首页 / 中间页 / 末页） | 逐段抄录，保留原始断行与标点 |
| 表格 | 全部（最多 3 张） | 抄录完整单元格，含表头层级与合并关系 |
| 图 | 3 张 | 记 bbox（页面坐标）+ 图注原文 + 图类型 |
| 公式 | 5 条（有编号者优先） | 记编号 + 人工转写 LaTeX |
| 页面 | 全部页 | 记页码、印刷页码（若有）、文本层有无 |

## 二、文件格式

`annotations.csv`（UTF-8-SIG，逗号分隔；字段如下）：

| 字段 | 含义 | 示例 |
|---|---|---|
| document_id | DOC-001 | DOC-005 |
| page_number | PDF 物理页 | 11 |
| element_type | text / table / figure / formula / page | table |
| bbox | x0,y0,x1,y1（pt）；文本可为空 | 56.7,210.3,540.2,330.8 |
| content | 文本原文 / 图注 / 公式 LaTeX / 表题 | "Table 1.1 Chemical components" |
| cells_json | 表格单元格（JSON 二维数组），非表为空 | [["","1#","2#"],["MgO","98.5","98.38"]] |
| n_rows / n_cols | 表格行列数 | 6 / 4 |
| status | specific / common / ood / unclear | specific |
| annotator | 标注人缩写 | LX |
| note | 歧义说明 | "表头跨两列，按原图合并" |

## 三、规则要点

1. **以原页截图为准**，不以历史解析结果为准（避免把历史错误带进 GT）。
   预填草稿（§三·五）是"效率模式"：**每一行都必须回原图核对后**才能把 `status` 改成 `specific`；
   若要做双人一致性 κ 或对外发表，必须走"从零标注"的严格模式，不得用草稿打底。
2. 表格：**保留合并单元格的真实跨度**（用空串表示被合并覆盖的位置，并在 note 说明）。
3. 公式：上下标必须写清（`G_V` 与 `G_\nu` 不同）；无法确定写 `unclear`。
4. 图：bbox 只需框住图体（不含图注），图注单独记 content。
5. 两人独立标注同一批 30 个样本，κ < 0.8 时先统一规则再继续。

## 三·五、预填草稿怎么审（推荐路径，约 1 小时）

从零抄录 3 篇约 4 小时。`make_draft_gt.py` 把框架的输出预填成草稿，人工只做三件判断：

| 动作 | 看什么 | 具体判据 |
|---|---|---|
| **删** | 彩色框框住的**不是**图/表（框在正文、页眉、公式上） | 该行整行删除 |
| **补** | 页面上有图/表，但**没有**彩色框 | 新增一行，手填 bbox 与 content |
| **改** | 框对了，但**列数/表头**不对（表格） | 改 `n_rows`/`n_cols`/`cells_json` |

### 第一步：生成草稿与核对图

```powershell
& $PY 06_Benchmark\make_draft_gt.py --docs DOC-010 DOC-002 DOC-005
```

产出：

- `ground_truth/annotations_draft.csv`：19 行草稿（3 篇 × 每类 3 个对象，按页展开），`status=draft`
- `ground_truth/review/DOC-xxx_pNNN_overlay.png`：每页一张，**蓝=表、绿=图、橙=公式、灰 cand=被丢弃的低分候选**

### 第二步：对着图逐张判

一张图上要做的事，按顺序：

1. 彩色框是否**贴合**对象（没框到正文、没切掉坐标轴）→ 不贴合就改 bbox
2. 页面上是否有**该有却没框**的图/表（漏检）→ 补一行
3. 灰色的 `cand` 框里有没有**其实是表/图**的（被误丢）→ 补一行
4. 表格：`n_cols` 与原文列数是否一致（这是 v0.6.0 列切分改动的核心验证点）

### 第三步：填审核单（推荐）或直接改 CSV

**推荐：Excel 审核单**——19 行 × 三列勾选，改完自动回写，`cells_json` 不会被动到。

```powershell
& $PY 06_Benchmark\make_review_sheet.py     # 生成 review_sheet.xlsx（含下拉与配色）
# 打开 06_Benchmark\ground_truth\review_sheet.xlsx，每行在【通过/存疑/删除】里只勾一个 Y
& $PY 06_Benchmark\build_annotations.py     # 校验勾选并生成 annotations.csv
```

`build_annotations.py` 会拦下三种情况：某行勾了 0 个、勾了 2 个、编号非法。
通过 → `specific`，存疑 → `unclear`，删除 → 该行不进 GT（框架若仍检出就算误检，这是应该的）。

**手工改 CSV**（不装 Excel 时）——只改这三列，其余保持原样：

| 列 | 改成什么 |
|---|---|
| `status` | 核对无误 → `specific`；**框架出网格了但内容读错、你说不清"算不算错" → `unclear`**；不在标注范围 → `ood`。**不能留 `draft`** |
| `annotator` | 你的缩写（如 `LX`） |
| `n_cols` / `cells_json` | 仅当列数或表头不对时改 |

`status` 三种取值在指标里的处理（`evaluation_metrics.py`）：

| status | 计入 P/R/F1 | 对应预测的处置 | 适用 |
|---|---|---|---|
| `specific` / `common` | ✅ 计入 | 正常算 TP / FP | 核对无误 |
| `unclear` | ❌ 不计入 | **豁免**：不算 TP 也不算 FP（记 `waived_preds`） | 位置对、内容读错（如 DOC-005 p21 表2.1 行列错位） |
| `ood` | ❌ 不计入 | 同上 | 不属于本次评测范围 |

> 为什么 `unclear` 要"豁免"而不是"删掉"：删掉这行后，同一页里**被正确检出**的那张表会变成误检
> （实测 P 从 1.00 掉到 0.50）；而直接当正常行又会让"内容读错"拿满分。豁免是唯一能让
> "检出对了、内容没读对"这件事既不冤枉也不洗白的处理方式。

### 第四步：跑评测

```powershell
& $PY 06_Benchmark\evaluation_metrics.py --gt 06_Benchmark\ground_truth\annotations.csv --pred 07_Outputs\processed --out 06_Benchmark\benchmark_result.json
```

**跑之前看它有没有警告**：若输出 `[警告] GT 中有 N 行 status=draft`，说明还有没审的行——此时 P/R/F1 等于框架自评，**不能对外报**。

### 读结果的正确姿势

| 字段 | 含义 | 注意 |
|---|---|---|
| `precision` / `recall` / `f1` | 检测级（有没有找到） | 分母只含**标注页**内的预测，见 `gt_scope_preds` |
| `scored_rows` / `excluded_rows` | 计入 / 被排除（unclear+ood）的 GT 行数 | 两者之和 = 该类型总行数 |
| `waived_preds` | 被排除行"认领"掉的预测数 | 账目核对：`gt_scope_preds = tp + fp + waived_preds` |
| `table_shape_match` | 行数+列数都对上的表占比 | **列切分问题的唯一直接指标**，比 cell_accuracy 敏感 |
| `cell_accuracy` | 单元格字符一致率 | 分母取 max(行)×max(列)，但单张表列错会被总格数稀释（269 格里错 8 格 → 仍 0.97），**必须与 shape_match 一起看** |
| `gt_coverage` | 标注页 / 有预测的页 | 19 行的样本只能说明"典型对象准不准"，**不能当作全量漏检率** |

### 这一轮样本的边界（必须写进任何对外结论）

- **n=19**（表 9 / 图 10），取自 3 篇、13 页；DOC-002 全篇 72 页、DOC-005 全篇 76 页，其余页未标。
- 抽样**不是随机**：优先挑了质量分低（C/B）的对象，所以指标偏保守，**不代表整体水平**。
- 只覆盖"检出 + 表格结构 + 表格字符"，**不含文本 CER**（需要标 `element_type=page` 的整页文本）。

## 四、当前状态

| 项 | 状态 |
|---|---|
| 标注样本 | **19 行已审**：`annotations.csv` 16 `specific` / 3 `unclear`（草稿在 `annotations_draft.csv`） |
| 核对图 | 13 张（`review/*.png`） |
| 双人一致性 | 未测（对外发表需补） |
| 可用指标 | **已有**：16 个计入对象 P/R/F1=1.00，`table_shape_match`/`cell_accuracy` 均 1.00；见 `../benchmark_result.json` |
| 自动复核 | GitHub Actions 在 push/PR 时跑冒烟测试（12 项） |

标注完成后，把 `annotations.csv` 放在本目录，运行：

```bat
python 06_Benchmark/evaluation_metrics.py --gt 06_Benchmark/ground_truth/annotations.csv ^
    --pred 07_Outputs/processed --out 06_Benchmark/benchmark_result.json
```
