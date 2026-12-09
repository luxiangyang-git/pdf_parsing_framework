# PDF 分类与路由规范

**实现**：`03_Engines/layout_parser/profile.py`（画像）+ `routing.py`（规则解释）+ `02_Configuration/routing_rules.yaml`
**原则**：先画像、再路由；规则写在 YAML，不允许把阈值散落在代码里。

---

## 一、文档画像：6 个统计量

对每页计算，再汇总为文档级指标（均来自 PyMuPDF 只读调用）：

| 变量 | 定义 | 用途 |
|---|---|---|
| `page_count` | PDF 物理页数 | 规模 |
| `median_chars_per_page` | 每页非空白字符数的中位数 | 判定有无文字层 |
| `empty_page_ratio` | 字符数 = 0 的页占比 | 判定扫描/空白页 |
| `image_page_ratio` | 含嵌入图的页占比 | 扫描件特征 |
| `line_page_ratio` | 含 >5 条细线（表格线）的页占比 | 表格可能性 |
| `two_column_ratio` | 文本块 x0 出现 >18% 页宽间隙的页占比 | 双栏/多栏 |

页级还记录：宽高、旋转角、文本块数、中位块宽、图注清单（类型/编号/文本/bbox）、是否空白页。

---

## 二、路由规则（`routing_rules.yaml`）

按顺序匹配，命中即停；条件为字符串表达式，仅支持 `< <= > >= == !=`。

| 规则 | 条件 | doc_type | 引擎 | 说明 |
|---|---|---|---|---|
| R1_scanned | `median_chars_per_page < 50` 且 `image_page_ratio >= 0.8` | scanned | layout, ocr, table, figure, formula | 纯扫描件 |
| R2_damaged_text | `50 ≤ median_chars < 200` 且 `empty_page_ratio ≤ 0.2` | hybrid | layout, text, ocr, table, figure, formula | 文字层损坏，文本与 OCR 并存 |
| R3_complex_two_column | `median_chars ≥ 200` 且 `two_column_ratio ≥ 0.5` | complex | layout, text, table, figure, formula | 双栏；阅读顺序未重排 |
| R4_text_layer | `median_chars ≥ 200` 且 `empty_page_ratio ≤ 0.2` | text_layer | layout, text, table, figure, formula | 常规 |
| fallback | 以上都不命中 | low_text | layout, text, ocr, table, figure, formula | 兜底 |

**执行细节**：
- 规则文件路径在 `parser_config.yaml → routing.rules_path`；文件缺失或表达式写错时，退回内置判定并在 `doc_profile.json` 里写 `routing_error`（不静默）。
- 变量名拼错会直接抛 `KeyError`，避免"规则写了但不生效"。

---

## 三、实测样例（2026-12-06）

| 文献 | 页 | 中位字符/页 | 图页比 | 双栏比 | 判定 | 实际引擎数 |
|---|---:|---:|---:|---:|---|---|
| DOC-002 | 72 | 0（无文字层） | 1.00 | 0.00 | scanned（R1） | OCR 63 条（3 页试跑） |
| DOC-004 | 5 | 1,648 | 0.60 | 1.00 | complex（R3） | 文本 347 + 图 5 |
| DOC-010 | 4 | 1,876 | 0.75 | 0.75 | complex（R3） | 文本 290 + 表 3 + 图 5 |
| DOC-013 | 4 | 2,282 | 0.50 | 0.75 | complex（R3） | 文本 269 + 表 2 + 图 3 + 公式 7 |

> 004/010/013 都是双栏期刊排版（`two_column_ratio` 0.75–1.0），规则判定与人工一致；002 为中位 0 字符的纯扫描件。

---

## 四、逐篇覆盖与调参

`routing_rules.yaml → overrides` 可按 `DOC-xxx` 强制引擎列表，优先级高于规则：

```yaml
overrides:
  DOC-005: [layout, ocr, table, figure, formula]   # 已知坏文字层
  DOC-019: [layout, text, table, figure, formula]  # 大文档，跳过 OCR
```

**使用建议**：
1. 先用 `document_classification.py` 生成画像并人工抽查 2–3 篇；
2. 只在规则明显错判时加 override，不要用它替代规则；
3. 修改规则后，在本文档第三节追加一行"实测样例"，保留变更痕迹。

---

## 五、新增规则的步骤

1. 在 `routing_rules.yaml` 的 `rules` 列表中插入（注意顺序即优先级）；
2. 条件只能用第一节的 6 个变量；
3. 在本文档第二节表格中补一行；
4. 跑 `document_classification.py --docs <样本>` 验证命中；
5. 若新规则改变了已有文档的判定，必须在 `技术路线说明.md` 的版本表里记录。

---

## 六、边界与已知问题

| 问题 | 现状 | 处理 |
|---|---|---|
| 双栏阅读顺序 | 未实现，仅标 `complex` | R1B 实现 `layout_order`（按 x 带聚类 + 栏内排序） |
| 混合型（部分页扫描、部分页文字层） | 已按页取非空文本（text 与 OCR 并存），但未逐页判定 | 后续用页级 `chars=0 & images>0` 逐页路由 |
| 图注识别依赖文字层 | 扫描件无法从 PDF 文本拿图注 | 需 OCR 文本框回填（`ocr_parser` 已有缓存接口） |
| 表格线数量阈值（>5） | 经验值，未标定 | GT 完成后按召回/误检调参 |
