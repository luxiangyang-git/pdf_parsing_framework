# 案例 05：中文路径下的环境自举

**一句话**：Windows 全中文路径下 `venv` 报 `ensurepip` 非零退出码，但 pip 实际可用；判据改为"venv 内 python 能否 `import pip`"。

## 复现条件

- 路径：`D:\CSU\硅钢\DEEPSEEK\pdf-parsing-framework-release`（含中文字符）
- 脚本：`../../bootstrap.ps1`
- 校验：`python 06_Benchmark/smoke_test.py --pdf-dir 08_Cases/raw_pdfs`

## 现象

在中文路径下执行 `bootstrap.ps1`：

1. `python -m venv venv` 返回非零退出码；
2. 输出中夹带 `ensurepip` 相关报错；
3. **但**生成的 venv 里 `python -m pip --version` 正常、`import pip` 成功；
4. 旧版脚本按退出码判定 → 误判失败，中断后续依赖安装。

## 根因

Windows 下 Python 的 `venv` 模块在中文路径 + 特定编码组合时，`ensurepip` 子进程输出/退出码异常，但 wheel 已实际解包完成。
即：**退出码为假失败（false negative），文件系统状态才是真实结果**。

## 修复

`bootstrap.ps1` 把判据从"venv 命令的退出码"改为"venv 内解释器的实际能力"：

```powershell
# 旧：if ($LASTEXITCODE -ne 0) { throw "venv 创建失败" }
# 新：不看退出码，看结果
& $venvPython -c "import pip" 2>$null
if ($LASTEXITCODE -eq 0) { $pipOk = $true }
```

同时保留 `PYTHONUTF8 = 1` 环境变量，减少中文路径下的编码干扰。

## 验证

| 场景 | 结果 |
|---|---|
| 发布目录（全中文路径）从零自举 | ✅ 成功，依赖装齐 |
| 自举后跑 `smoke_test.py --pdf-dir 08_Cases/raw_pdfs` | ✅ **PASS 12/12** |
| 干净导出到另一中文路径再自举 | ✅ 成功 |

## 可复用教训

1. **判"结果"不判"退出码"**：当工具在异常环境下有已知假失败时，用能力探测（`import pip`）替代进程退出码，更贴近真实状态。
2. **中文路径要显式设 UTF-8**：`PYTHONUTF8=1` 是低成本的保险。
3. **发布前要在真实目标环境自举一次**：本例在原开发目录不暴露，只在"干净导出 + 中文路径"时触发——发布冒烟测试是唯一能抓住它的手段。
