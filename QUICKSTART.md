# 快速上手（第一次用，从这里开始）

这份文档假设你刚把这个仓库 clone 到本机、**还没装任何 Python 环境**。
全程只需两次双击，不需要改配置文件。

---

## 0. 你需要准备什么

- **Windows 10/11**（脚本是 `.bat` + PowerShell 5.1；其它系统见 `RUNBOOK.md` 的手工步骤）
- **Python 3.10+**（没有也能装：到 <https://www.python.org/downloads/> 下载安装，
  安装时勾选 **Add Python to PATH**）。已经装过就跳过。
- 要解析的 PDF（任意位置都行）

> 有 Python 3.10+ 就能跑**文字层 PDF**——这是最常见的情况，也是"clone 后开箱可用"的范围。
> 纯扫描件需要额外装 MinerU / PaddleOCR，见第 4 节和 `DEPENDENCIES.md`。

---

## 1. 一键安装环境

双击仓库根目录的 **`一键安装.bat`**。

它会：找到本机 Python → 建独立虚拟环境（默认在**仓库旁边**的 `..\_envs\pdf_r1a`，
窗口里会打印实际路径）→ 装好 `pymupdf / PyYAML / Pillow / openpyxl`。
已装过再跑一次只会补依赖，可重复执行。环境放在仓库外是为了不被 git 跟踪、升级仓库时不受影响。

看到 `[完成] 环境就绪` 即可。若报"找不到 Python"，装好 Python 后重试；
或按提示用 `-Python` 指定解释器路径。之后的解析脚本会自动找到这个环境，不用你记路径。

> 这一步约 1–3 分钟，只联网下载这几个小包，不下载任何大模型。

---

## 2. 解析 PDF

双击 **`解析PDF.bat`**，依次：

1. 弹文件选择框 → 选一个或多个 PDF（任意位置）
2. 问是否启用 MinerU → 文字层 PDF 选 **否**
3. 问是否用 OCR 补正文 → 文字层 PDF 选 **否**
4. 问输出到哪 → 选 **是**（框架内默认位置）

跑完窗口会打印两行路径：

| 路径 | 内容 |
|---|---|
| `08_Deliverables\<运行号>\` | **给人看**：每篇一文件夹，正文 txt、表格 csv/xlsx、图与公式截图、逐页图 |
| `07_Outputs\reports\<运行号>\quality.md` | **质量报告**：A/B/C/D 评级、待处理问题、抽检建议 |

`quality.md` 怎么读见 `RUNBOOK.md` §4.54；`08_Deliverables` 的目录说明见 `README.md` 第二节。

---

## 3. 不用弹窗的命令行方式

```powershell
# 在仓库根目录执行
powershell -ExecutionPolicy Bypass -File .\run_pdf.ps1 -NoDialog -Files @("D:\path\to\文献010.pdf")

# 常用开关：
#   -Mineru        启用 MinerU（需先装，见第 4 节）
#   -Ocr           启用 PaddleOCR（需先装）
#   -Out D:\myout  自定义输出根目录（会在其下建 07_Outputs 和 08_Deliverables）
#   -Audit         解析后自动跑交付前自检
```

文件名为 `文献010.pdf` 或 `010.pdf` 会沿用编号 `DOC-010`；其它名字自动从 `DOC-901` 开始分配。

---

## 4. 扫描件增强（可选，需自行安装）

**文字层 PDF 不需要这一节。** 只有纯图片扫描件、或扫描件表格需要更准的结构时才装。

| 能力 | 什么时候需要 | 安装与配置 |
|---|---|---|
| **MinerU 2.7.6** | 扫描件的表格/图区内容增强 | 见 `DEPENDENCIES.md` §MinerU。装好后把 `run_mineru.bat` 放到仓库**旁边**的 `_tools\mineru\` 或仓库内 `tools\`，配置 `launcher: auto` 会自动找到 |
| **PaddleOCR 3.7.0** | 无文字层页面的正文识别 | 见 `DEPENDENCIES.md` §PaddleOCR。解释器放到约定位置（见下），配置 `ocr: auto` 自动探测 |

两者的路径**都不用写进配置**——框架从仓库根逐级向上探测，详见 `framework_core._ENV_HINTS`
与 `mineru_parser.resolve_launcher`。

OCR 模型缓存必须放在**纯 ASCII 路径**（如 `D:\paddle_models`）；`cache_home: auto` 会向上找名为
`paddle_models` 的目录，或你在 `02_Configuration/parser_config.yaml` 里填绝对路径覆盖。

> 为什么模型不随仓库分发：MinerU 模型约 4.8 GB、PaddleOCR 约 930 MB，且虚拟环境里写死了
> 创建时的绝对路径，换机器不可用。所以只分发代码，环境各自安装。

---

## 5. 自检与排错

```powershell
# 冒烟测试：验证安装是否正确（需要 文献010.pdf / 文献013.pdf）
& _envs\pdf_r1a\Scripts\python.exe 06_Benchmark\smoke_test.py --pdf-dir "D:\你的语料目录"
# 全 PASS 输出 PASS 12/12，退出码 0

# 交付前自检（检查图/公式/表格裁切是否可疑）
& _envs\pdf_r1a\Scripts\python.exe 06_Benchmark\audit_crops.py --run <运行号>
```

常见问题见 `RUNBOOK.md` 最后一节；版本变更与缺陷记录见 `CHANGELOG.md`。
