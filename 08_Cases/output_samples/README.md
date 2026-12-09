# 解析结果长什么样（输出样本）

前面 6 个案例讲的是"怎么修"，这里直接给你看**框架最终吐出来的东西**。
样本全部由本仓库的代码在 2026-12-10 实跑生成（`DOC-010` / `DOC-013`，命令见文末），**不是手工编的**。
只放了少量代表性文件，目的是让你一眼看懂四类产物；完整输出跑一次就有。

## 四类产物速览

| 类型 | 本目录文件 | 来源字段 | 怎么看 |
|---|---|---|---|
| **文本** | `text/DOC-010-P001.txt` | `ir.jsonl` 的 `processed_content`，按 `reading_order` 重排 | 纯文本，标题→作者→摘要→关键词→正文，可直接读 |
| **表格** | `tables/DOC-010-P002-TB01.csv` 等 3 个 | `processed/<DOC>/tables/*.csv`，同页 IR 字段 `cells` | Excel/记事本打开；TB02 是案例 01 修好的 5×6 表 |
| **图** | `figures/DOC-010-P002-FG01.png` | `raw/<RUN>/figures/` 的裁切图，IR 里 `image_path` 指向它 | 就是原 PDF 里那张 SEM 图，已按 bbox 裁出 |
| **公式** | `formulas/DOC-013-P002-EQ01.png` | `raw/<RUN>/formulas/` 的公式截图，IR 字段含编号 | 按编号锚定的公式图像；DOC-013 共 7 条 |

## 表格样本：合并单元格真的还原了

`tables/DOC-010-P003-TB01.csv`（案例 01 的 P0 修复结果）：

```csv
编号,底层表观质量 (肉眼观察),附着性,层间电阻 Ω·mm2,磁性能,
,,,,铁损P17/50 W/kg,磁感应强度 B8/T
1,颜色均匀，表面光滑,C,534.6,1.145,1.876
...
```

- 表头是**两行**：第一行 `磁性能` 独占一个 `colspan=2`（后面跟一个空占位列），第二行给出 `铁损` / `磁感应强度` 两个子列；
- 这种"组标题 + 子列"的结构在 IR 的 `cell_spans` 字段里以 `{row, col, rowspan, colspan, text}` 明确记录，下游可精确复原。

对比一下修复前的草稿标注（`../ground_truth/annotations_draft.csv` 里 DOC-010 p3 那行）就能看出差异。

## 文本样本：一处已知局限，不藏着

`text/DOC-010-P001.txt` 是按 `reading_order` 排的，你能看到摘要部分有轻微乱序
（"摘 要"一行与它的续行没有紧挨）——这正是 README「已知局限」里的**双栏阅读顺序未重排**。
框架目前只标记 `complex` 并给出建议顺序，不做跨栏重排，下游按 bbox 自行处理。
把它放进来是为了让你看到**真实输出**，包括还没解决的地方。

## 统一的交付物：IR

上面四类都是给人看的拆解视图；程序真正只需要一个文件——

```
processed/<DOC>/ir.jsonl   每行一个元素，含 element_type / bounding_box /
                            processed_content / cells / cell_spans / caption / quality_status …
```

文本、表格、图、公式**同构地躺在这一份 JSONL 里**，用 `element_type` 区分。
本目录的四个样文件分别就是从它拆出来给人看的。

## 复现命令

```powershell
$PY = "<bootstrap 输出的 python.exe>"
& $PY 04_Pipeline\parsing_orchestrator.py --docs 010 013 `
    --pdf-dir 08_Cases\raw_pdfs --outputs-root 08_Cases\_build_outputs --run-id CASEDEMO
```

样本取自该次运行的以下路径：

- `08_Cases/_build_outputs/processed/DOC-010/ir.jsonl` → `text/`
- `08_Cases/_build_outputs/processed/DOC-010/tables/*.csv` → `tables/`
- `08_Cases/_build_outputs/raw/CASEDEMO/figures/DOC-010/` → `figures/`
- `08_Cases/_build_outputs/raw/CASEDEMO/formulas/DOC-013/` → `formulas/`

> 注：完整运行产物未随仓库发布（避免冗余），本目录是挑出来的样本；跑一次命令即可全量生成。
