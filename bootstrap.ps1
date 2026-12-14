# -*- coding: utf-8 -*-
# PDF Parsing Framework —— 一键建环境（Windows PowerShell 5.1+）
#
# 用法（在任意目录执行）：
#   powershell -ExecutionPolicy Bypass -File .\bootstrap.ps1
#   powershell -ExecutionPolicy Bypass -File .\bootstrap.ps1 -Python "C:\Python313\python.exe"
#   powershell -ExecutionPolicy Bypass -File .\bootstrap.ps1 -EnvDir D:\envs\pdfparse
#
# 做三件事：
#   1) 用系统 Python 建独立 venv（默认 <框架上级>/_envs/pdf_r1a，与框架并列，不进代码目录）
#   2) 装 requirements.txt（pymupdf / PyYAML / Pillow）
#   3) 探测可选工具（MinerU 启动器、PaddleOCR），只报告不安装
#
# 幂等：已存在的 venv 只补装依赖，不重建。

param(
    [string]$EnvDir = "",
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Parent = Split-Path -Parent $Root
$GrandParent = Split-Path -Parent $Parent

if (-not $EnvDir) {
    # 默认位置：优先复用已存在的 venv（_tools 为集中目录），否则建在框架上级
    $cands = @(
        (Join-Path $Parent "_envs\pdf_r1a"),
        (Join-Path $GrandParent "_envs\pdf_r1a"),
        (Join-Path $GrandParent "_tools\env_pdf_r1a")
    )
    $EnvDir = $cands[0]
    foreach ($c in $cands) {
        if (Test-Path (Join-Path $c "Scripts\python.exe")) { $EnvDir = $c; break }
    }
}
$EnvDir = [System.IO.Path]::GetFullPath($EnvDir)

function Get-PyVersion($exe, $pre) {
    try {
        $out = & $exe @pre -c "import sys;print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) { return ($out | Select-Object -First 1).Trim() }
    } catch { }
    return $null
}

# ---------------------------------------------------------------- 1) 找解释器
Write-Host "[1/3] 定位 Python ..." -ForegroundColor Cyan
$picked = $null
if ($Python) {
    if (-not (Test-Path $Python)) { throw "指定的解释器不存在：$Python" }
    $v = Get-PyVersion $Python @()
    if (-not $v) { throw "该解释器不可用（版本探测失败）：$Python" }
    $picked = @{ exe = $Python; pre = @(); ver = $v }
} else {
    # 候选顺序：py 启动器 -> 常见安装目录 -> PATH 中的 python（排除 Microsoft Store 别名）
    $cands = @()
    foreach ($tag in @("-3.13", "-3.12", "-3.11", "-3.10", "-3")) {
        if (Get-Command "py" -ErrorAction SilentlyContinue) {
            $cands += @{ exe = "py"; pre = @($tag) }
        }
    }
    $dirs = @(
        "$env:LOCALAPPDATA\Programs\Python",
        "C:\",
        "$env:ProgramFiles",
        "$env:USERPROFILE",
        "C:\ProgramData"
    )
    foreach ($d in $dirs) {
        foreach ($pat in @("Python3*", "Anaconda3", "miniconda3", "anaconda3")) {
            Get-ChildItem -Path $d -Filter $pat -Directory -ErrorAction SilentlyContinue |
                ForEach-Object {
                    $exe = Join-Path $_.FullName "python.exe"
                    if (Test-Path $exe) { $cands += @{ exe = $exe; pre = @() } }
                }
        }
    }
    # 本机沙箱自带的私有解释器（WorkBuddy）；无此目录时探测自然跳过
    Get-ChildItem -Path "$env:USERPROFILE\.workbuddy\binaries\python\versions" -Directory -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending |
        ForEach-Object {
            $exe = Join-Path $_.FullName "python.exe"
            if (Test-Path $exe) { $cands += @{ exe = $exe; pre = @() } }
        }
    # PATH 里的 python：用 where.exe 取全部，跳过 WindowsApps 存根
    $where = & where.exe python 2>$null
    foreach ($p in @($where)) {
        if (-not $p) { continue }
        if ($p -match "WindowsApps") { continue }
        $cands += @{ exe = $p; pre = @() }
    }

    foreach ($c in $cands) {
        $v = Get-PyVersion $c.exe $c.pre
        if ($v) { $picked = @{ exe = $c.exe; pre = $c.pre; ver = $v }; break }
    }
}
if (-not $picked) {
    throw ("找不到可用的 Python 3.10+。" +
           "已尝试 py 启动器、常见安装目录与 PATH。请安装 Python 后用 -Python 指定，例如：" +
           "  -Python `"C:\Python313\python.exe`"")
}
$verParts = $picked.ver.Split(".")
if ([int]$verParts[0] -lt 3 -or ([int]$verParts[0] -eq 3 -and [int]$verParts[1] -lt 10)) {
    throw "Python 版本过低（$($picked.ver)），需要 3.10+"
}
Write-Host ("      -> {0} {1} (Python {2})" -f $picked.exe, ($picked.pre -join " "), $picked.ver)

# ---------------------------------------------------------------- 2) 建 venv + 装依赖
Write-Host "[2/3] 创建虚拟环境并安装依赖 ..." -ForegroundColor Cyan
$Vpy = Join-Path $EnvDir "Scripts\python.exe"
if (Test-Path $Vpy) {
    Write-Host "      venv 已存在，复用：$EnvDir"
} else {
    Write-Host "      新建 venv：$EnvDir"
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $EnvDir) | Out-Null
    $sysPre = $picked.pre
    # Windows 中文路径下的坑：venv 拉起 ensurepip 子进程时，路径里的中文会按
    # 系统 ANSI 码页解码成乱码（实测 `硅钢` -> `纭呴挗`），venv 命令返回非零。
    # 但实测 pip 已正确落盘、可 import——属于"假失败"，不能用退出码判成败。
    # 同理，PYTHONUTF8=1 在本机实测也压不住这个报错，所以不靠它。
    # 真正判据：venv 里的 python 能否 import pip。
    $env:PYTHONUTF8 = "1"       # 仍设上：能减少部分解释器的乱码；只影响本进程
    & $picked.exe @sysPre -m venv $EnvDir
    $venvRc = $LASTEXITCODE
    if (-not (Test-Path $Vpy)) { throw "创建 venv 失败：未生成 python.exe（退出码 $venvRc）" }
    & $Vpy -c "import pip" 2>$null
    if ($LASTEXITCODE -ne 0) { throw "创建 venv 失败：pip 不可用（venv 退出码 $venvRc）" }
}
& $Vpy -m pip install --upgrade pip --quiet
& $Vpy -m pip install -r (Join-Path $Root "requirements.txt") --quiet
if ($LASTEXITCODE -ne 0) { throw "安装 requirements.txt 失败" }

$check = & $Vpy -c "import pymupdf,yaml,PIL;print('pymupdf',pymupdf.VersionBind)" 2>$null
Write-Host "      $($check -join ' | ')"

# ---------------------------------------------------------------- 3) 探测可选工具
Write-Host "[3/3] 探测可选工具 ..." -ForegroundColor Cyan
$mineruCands = @(
    (Join-Path $Parent "文献公式\_env\run_mineru.bat"),
    (Join-Path $Parent "_env\run_mineru.bat"),
    (Join-Path $Root  "tools\run_mineru.bat")
)
$found = @($mineruCands | Where-Object { Test-Path $_ })
if ($found.Count -gt 0) {
    Write-Host "      MinerU 启动器：$($found[0])" -ForegroundColor Green
    Write-Host "        （parser_config.yaml 的 engines.mineru.launcher 可填 auto 自动探测）"
} else {
    Write-Host "      MinerU 启动器：未找到 -> 扫描件表格只能出文字网格（--mineru 不可用）" -ForegroundColor Yellow
    Write-Host "        需要时见 RUNBOOK.md §6"
}
$paddle = & $Vpy -c "import importlib.util as u;print('yes' if u.find_spec('paddleocr') else 'no')" 2>$null
if (($paddle -join "") -eq "yes") {
    Write-Host "      PaddleOCR：已安装" -ForegroundColor Green
} else {
    Write-Host "      PaddleOCR：未安装（可选，见 requirements-optional.txt）" -ForegroundColor DarkGray
}

# ---------------------------------------------------------------- 完成
Write-Host "============================================================" -ForegroundColor Green
Write-Host "完成。冒烟命令（把 010 换成 Original-literature 里的编号）：" -ForegroundColor Green
Write-Host "  `$env:CODEBUDDY_SAFE_DELETE_ENABLED=0   # 仅本机沙箱需要，普通机器可省" -ForegroundColor DarkGray
Write-Host "  & `"$Vpy`" `"$Root\04_Pipeline\parsing_orchestrator.py`" --docs 010"
Write-Host "------------------------------------------------------------"
Write-Host "产物：$Root\07_Outputs\   (raw / processed / reports)"
Write-Host "手册：$Root\RUNBOOK.md"
Write-Host "============================================================" -ForegroundColor Green
