# 案例集（Cases）

本目录收录 **6 个可对着原始 PDF 复现的真实案例**，覆盖 P0/P1 缺陷修复、表头重建、扫描件能力边界、Windows 自举、Gold Standard 评测。
每个案例都给出：**现象（含数值）→ 根因 → 修复 → 验证 → 可复用教训**，并指向 `raw_pdfs/` 中的具体页码和 `review/` 中的核对图。

想直接看**最终结果长什么样**？去 [`output_samples/README.md`](output_samples/README.md)——里面有实跑生成的文本、表格、图、公式四类样本（共 319 KB）。

---

## 案例索引

| # | 案例 | 对象 | 核心问题 | 结论 |
|---|---|---|---|---|
| 01 | [表头合并单元格还原](case_01_colspan.md) | DOC-010 p2/p3 表2/表3 | `colspan` 未还原，组标题只落最右子列 | ✅ v0.6.6 已修 |
| 02 | [图框上界误吃正文](case_02_figure_trim.md) | DOC-002 p22 图1-2 | MinerU 划块把引出段算进图区 | ✅ v0.6.6 已修 |
| 03 | [密集表格表头重建](case_03_header_rebuild.md) | DOC-006（32 表 / 20 公式） | 表题续行当锚点、真列缝误并 | ✅ 11 张补回表头 |
| 04 | [扫描件表格的能力边界](case_04_scan_limits.md) | DOC-002 p10/p14、DOC-005 p21 | MinerU 网格并格/串行 | ⚠️ 框架侧不可修 |
| 05 | [中文路径下的环境自举](case_05_bootstrap.md) | `bootstrap.ps1` | venv 退出码假失败 | ✅ 改判 pip 可用性 |
| 06 | [Gold Standard 评测落地](case_06_gold_standard.md) | 19 行标注 / 3 篇 13 页 | 无 GT 时指标是自证 | ✅ 13/19 通过 |

另见 **[`output_samples/`](output_samples/README.md)**：从 DOC-010/013 实跑结果中挑出的文本、表格（含修复后的合并表头）、图、公式样本，直接展示最终产物。

---

## 语料与核对图

- `raw_pdfs/`：10 篇原始 PDF（按 `document_id` 命名），与 `06_Benchmark/test_documents/manifest.csv` 一一对应。**语料有各自版权，仅用于复现本框架的解析行为；再分发前请自行确认授权。**
- `review/`：13 张标注核对图，**蓝=表、绿=图、橙=公式、灰=框架丢弃的低分候选**。打开一张就能肉眼判断框选是否贴合。
- 语料来源与映射见 `raw_pdfs/README.md`。

---

## 从案例复现

```powershell
# 1) 建环境（一次）
powershell -ExecutionPolicy Bypass -File .\bootstrap.ps1
$PY = "<bootstrap 输出的 python.exe>"

# 2) 用案例语料跑 P0 案例（DOC-010，4 页，约 4 秒）
& $PY 04_Pipeline\parsing_orchestrator.py --docs 010 --pdf-dir 08_Cases\raw_pdfs

# 3) 发布冒烟测试（12 项断言，含表2/表3 的 colspan/rowspan）
& $PY 06_Benchmark\smoke_test.py --pdf-dir 08_Cases\raw_pdfs
# 预期：PASS 12/12
```

`--pdf-dir` 让框架直接读本目录的 `文献010.pdf` / `文献013.pdf`，无需再自备语料。
其余案例的具体页码、命令和预期数值见各案例文档。

---

## 这些案例回答了什么

1. **能不能复现？** — 案例 01/02 给出修复前后的精确 bbox 与网格结构，跑一次冒烟即可比对。
2. **别人能不能信？** — 案例 06 说明 1.00 的 P/R/F1 为什么不能单独对外报，以及 13/19 通过率怎么来的。
3. **边界在哪里？** — 案例 04 明确扫描件表格上限由 MinerU 决定，框架侧无法再修；能力边界表见 `README.md` 开头。

> 说明：`raw_pdfs/` 内的原始文献 PDF 约 150MB 且涉版权，未纳入仓库；复现案例时从语料库 `Original-literature/` 取同名文件。
