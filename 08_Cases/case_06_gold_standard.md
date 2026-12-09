# 案例 06：Gold Standard 评测落地

**一句话**：没有人工 GT 时，`quality_score` / token 覆盖率只是自证；本案例给出 19 行标注 → 审核 → 可解释指标的完整路径。

## 什么是 Gold Standard（以及为什么必须先做）

Gold Standard 是**人工逐条核对过的参考答案**。本框架的检测 P/R/F1、单元格准确率等，**只有对着它才算数**。

| 没有 GT 时 | 有了 GT 后 |
|---|---|
| `quality_score` / token 覆盖率 = 内部一致性，不能证明"对" | P/R/F1、cell_accuracy、shape_match 可计算 |
| 数字无法对外引用 | 可引用，但必须带样本边界 |

R1A 阶段的结论：历史报告里的 token 覆盖率等数字只能当"参照系"，不能当本框架的成绩。

## 复现材料

- 语料：`raw_pdfs/文献010.pdf` / `文献002.pdf` / `文献005.pdf`
- 核对图：`review/*.png`（13 张，**蓝=表、绿=图、橙=公式、灰=框架丢弃的低分候选**）
- 数据：`../../06_Benchmark/ground_truth/annotations.csv`（19 行）、`annotations_draft.csv`
- 脚本：`../../06_Benchmark/make_draft_gt.py`、`make_review_sheet.py`、`build_annotations.py`、`evaluation_metrics.py`

## 四步流程（约 1 小时，而非从零标注的 4 小时）

```powershell
# 1) 预填草稿（框架输出 → 19 行 draft）
& $PY 06_Benchmark\make_draft_gt.py --docs DOC-010 DOC-002 DOC-005

# 2) 生成 Excel 审核单，每行勾【通过 / 存疑 / 删除】三选一
& $PY 06_Benchmark\make_review_sheet.py
# 打开 06_Benchmark\ground_truth\review_sheet.xlsx 勾选

# 3) 防呆回写（拦 0 勾 / 2 勾 / 非法编号）
& $PY 06_Benchmark\build_annotations.py

# 4) 评测
& $PY 06_Benchmark\evaluation_metrics.py `
    --gt 06_Benchmark\ground_truth\annotations.csv `
    --pred 07_Outputs\processed --out 06_Benchmark\benchmark_result.json
```

### 人工只做三件事

| 动作 | 看什么 | 具体判据 |
|---|---|---|
| **删** | 彩色框框住的不是图/表（框在正文、页眉、公式上） | 整行删除 |
| **补** | 页面上有图/表却没有彩色框（漏检） | 新增行，手填 bbox 与 content |
| **改** | 框对了但列数/表头不对 | 改 `n_rows` / `n_cols` / `cells_json` |

## `unclear` 状态的设计：为什么"豁免"而不是"删掉"

三个状态的指标处理（`evaluation_metrics.py`）：

| status | 计入 P/R/F1 | 对应预测 | 适用 |
|---|---|---|---|
| `specific` / `common` | ✅ | 正常算 TP / FP | 核对无误 |
| `unclear` | ❌ | **豁免**：不算 TP 也不算 FP（记 `waived_preds`） | 位置对、内容读错（如 DOC-005 p21 表2.1） |
| `ood` | ❌ | 同上 | 不在评测范围 |

**关键推理**：DOC-005 p21 表2.1 网格错乱，若把这行从 GT **删掉**，同一页那张"框对了但读错了"的表就会变成误检 —— 实测 P 从 1.00 掉到 0.50；若**当正常行**，内容读错又拿满分。豁免是唯一既不冤枉也不洗白的处理。

## 首轮结果（n=19，3 篇 13 页）

| 指标 | 数值 | 说明 |
|---|---|---|
| 检出 Precision / Recall / F1 | **1.00 / 1.00 / 1.00** | 13 个计入对象全命中 |
| `table_shape_match` | 1.00 | 计入的 4 张表行列全对 |
| `cell_accuracy` | 1.00 | 92 个单元格全对 |
| **对象通过率** | **13/19 = 68%** | ← **这才是对外该报的数字** |

分类型：图 **9/10 = 90%**，表 **4/9 = 44%**——短板集中在表格结构。

v0.6.6 修复案例 01/02 后（GT 待人工复核），预期通过率 **16/19 = 84%**，表 **6/9 = 67%**，图 **10/10 = 100%**；剩余 3 条全部是 MinerU 网格问题（案例 04）。

## 样本边界（对外引用必须带）

- **n=19**（表 9 / 图 10），取自 3 篇 13 页；DOC-002 全篇 72 页、DOC-005 全篇 76 页，其余页未标。
- 抽样**不是随机**：优先挑质量分低（B/C）的对象，指标偏保守，**不代表整体水平**。
- 只覆盖"检出 + 表格结构 + 表格字符"，**不含文本 CER**（需标 `element_type=page` 的整页文本）。
- 双人一致性 κ 尚未测；若要对外发表，须走"从零标注"严格模式，不得用草稿打底。

## 可复用教训

1. **先建 GT，再谈准确率**——否则一切分数都是自证。
2. **预填草稿 + 三选一审核单**把 4 小时压缩到 1 小时，且防呆脚本挡住勾选错误。
3. **"存疑"需要第三种状态**：强制二元（对/错）会同时制造误判和洗白，豁免是更诚实的中间态。
4. **报指标必须带分母和抽样方式**：13/19 与 P/R/F1=1.00 不矛盾，前者才是完整结论。
