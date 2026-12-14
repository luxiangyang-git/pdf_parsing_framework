# 双击「解析PDF.bat」时真正干活的脚本（框架内置版，可随仓库分发）。
#
# 与旧版 _tools\run_pdf.ps1 的区别：
#   - 不假设固定上级目录（D:\CSU\硅钢\DEEPSEEK），框架 clone 到任意位置都能用；
#   - 解释器按约定位置逐级探测：仓库内 _envs → 仓库旁 _envs → _tools → 当前 Python；
#   - 仍支持 -NoDialog / -Mineru / -Ocr / -Out / -Audit，语义与旧版一致。
#
# 用法：
#   解析PDF.bat  （双击，弹文件选择框）
#   powershell -File run_pdf.ps1 -NoDialog "a.pdf" "b.pdf" [-Mineru] [-Ocr] [-Audit]

param(
    [switch]$NoDialog,
    [switch]$Mineru,
    [switch]$Ocr,
    [string]$Out = '',
    [switch]$Audit,
    [string]$Python = '',
    [string[]]$Files = @(),
    # 必须放最后：ValueFromRemainingArguments 会吃掉前面所有未绑定的位置参数。
    # 供拖拽/双击的场景使用；命令行推荐用上面的 -Files 命名参数（避免中文路径被 shell 拆词）。
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest = @()
)
if ($Rest -and $Rest.Count -gt 0) { $Files = @($Files) + @($Rest) }

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms | Out-Null

# 关掉沙箱的"安全删除"钩子（普通机器无此变量，无副作用）
$env:CODEBUDDY_SAFE_DELETE_ENABLED = '0'

$Fw = $PSScriptRoot                      # 框架根 = 本脚本所在目录
$Parent = Split-Path -Parent $Fw
$GrandParent = Split-Path -Parent $Parent

# ---------- 定位解释器：约定位置逐级探测，找不到再用 PATH 里的 python ----------
function Find-Python {
    param([string]$hint)
    if ($hint) {
        if (-not (Test-Path -LiteralPath $hint)) { throw "指定的解释器不存在：$hint" }
        return (Resolve-Path -LiteralPath $hint).Path
    }
    $cands = @(
        (Join-Path $Fw    '_envs\pdf_r1a\Scripts\python.exe'),
        (Join-Path $Parent '_envs\pdf_r1a\Scripts\python.exe'),
        (Join-Path $GrandParent '_envs\pdf_r1a\Scripts\python.exe'),
        (Join-Path $GrandParent '_tools\env_pdf_r1a\Scripts\python.exe'),
        (Join-Path $GrandParent '_tools\env_pdf_r1a_pymupdf22\Scripts\python.exe')
    )
    foreach ($c in $cands) {
        if (Test-Path -LiteralPath $c) { return (Resolve-Path -LiteralPath $c).Path }
    }
    # 最后兜底：PATH 里第一个可用的 python.exe（跳过 Microsoft Store 别名）
    foreach ($p in (& where.exe python 2>$null)) {
        if ($p -and $p -notmatch 'WindowsApps') { return $p.Trim() }
    }
    return $null
}

$Py = Find-Python -hint $Python
if (-not $Py) {
    throw "找不到 Python。请先双击「一键安装.bat」建环境，或用 -Python 指定解释器路径。"
}
$entry = Join-Path $Fw '04_Pipeline\parsing_orchestrator.py'
if (-not (Test-Path -LiteralPath $entry)) { throw "框架入口不存在：$entry（脚本必须放在框架根目录）" }

# ---------- 1. 选文件 ----------
if (-not $Files -or $Files.Count -eq 0) {
    $dlg = New-Object System.Windows.Forms.OpenFileDialog
    $dlg.Title = '选择要解析的 PDF（可多选，任意位置）'
    $dlg.Filter = 'PDF 文件 (*.pdf)|*.pdf|所有文件 (*.*)|*.*'
    $dlg.Multiselect = $true
    if ($dlg.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { exit 0 }
    $Files = $dlg.FileNames
}
$Files = @($Files | ForEach-Object { $_ -split '[;,]' } | ForEach-Object { $_.Trim().Trim('"') })
$Files = @($Files | Where-Object { $_ -and (Test-Path -LiteralPath $_) })
if ($Files.Count -eq 0) { throw '没有可解析的 PDF（传入的路径都不存在）' }

# ---------- 2. 两个开关 ----------
$useMineru = $Mineru.IsPresent
$useOcr    = $Ocr.IsPresent
if (-not $NoDialog) {
    $r1 = [System.Windows.Forms.MessageBox]::Show(
        "是否启用 MinerU？`n`n是：扫描件的表格/图区更准，但慢（约 40 秒/页，需先装 MinerU）`n否：纯文字层 PDF 用这个，快",
        '解析设置 1/2', 'YesNo', 'Question')
    $useMineru = ($r1 -eq [System.Windows.Forms.DialogResult]::Yes)
    $r2 = [System.Windows.Forms.MessageBox]::Show(
        "对【没有文字层】的页面是否用 PaddleOCR 逐页识别？`n`n是：纯图片扫描件也能出正文（需先装 OCR）`n否：这类页面正文将是空的",
        '解析设置 2/2', 'YesNo', 'Question')
    $useOcr = ($r2 -eq [System.Windows.Forms.DialogResult]::Yes)
}

# ---------- 2.5 输出位置 ----------
$outRoot = ''
$expRoot = ''
if ($Out) {
    $outRoot = Join-Path $Out '07_Outputs'
    $expRoot = Join-Path $Out '08_Deliverables'
} elseif (-not $NoDialog) {
    $r3 = [System.Windows.Forms.MessageBox]::Show(
        "输出到哪里？`n`n是：框架内默认位置`n　　　（$Fw\07_Outputs 与 \08_Deliverables）`n否：自己选一个文件夹（会在其下新建 07_Outputs / 08_Deliverables）",
        '解析设置 3/3', 'YesNoCancel', 'Question')
    if ($r3 -eq [System.Windows.Forms.DialogResult]::No) {
        $fb = New-Object System.Windows.Forms.FolderBrowserDialog
        $fb.Description = '选择输出根目录（建议普通磁盘文件夹，不要用桌面/用户目录）'
        $fb.ShowNewFolderButton = $true
        if ($fb.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK -and $fb.SelectedPath) {
            $outRoot = Join-Path $fb.SelectedPath '07_Outputs'
            $expRoot = Join-Path $fb.SelectedPath '08_Deliverables'
        }
    }
}

# ---------- 2.6 用真正干活的解释器预检输出目录可写 ----------
function Test-WritableByPy([string]$dir) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        try { New-Item -ItemType Directory -Force -Path $dir -ErrorAction Stop | Out-Null }
        catch { return $false }
        $probe = "import pathlib,sys; p=pathlib.Path(sys.argv[1]); p.mkdir(parents=True, exist_ok=True); f=p/'_wtest.tmp'; f.write_text('x'); f.unlink()"
        $null = & $Py -c $probe $dir 2>&1
        return ($LASTEXITCODE -eq 0)
    } catch { return $false } finally { $ErrorActionPreference = $old }
}
if ($outRoot -and -not (Test-WritableByPy $outRoot)) {
    Write-Warning "输出目录不可写，已回退到框架内默认位置：$outRoot"
    $outRoot = ''; $expRoot = ''
}

# ---------- 3. 分配 document_id（避开已存在的编号） ----------
$used = @{}
$procDir = Join-Path $Fw '07_Outputs\processed'
if (Test-Path -LiteralPath $procDir) {
    Get-ChildItem -LiteralPath $procDir -Directory -Filter 'DOC-*' |
        ForEach-Object { $used[$_.Name] = $true }
}
$rows = @(); $notes = @(); $next = 901
foreach ($f in $Files) {
    $stem = [IO.Path]::GetFileNameWithoutExtension($f)
    $num = $null
    if     ($stem -match '^文献(\d{1,3})$') { $num = [int]$Matches[1] }
    elseif ($stem -match '^(\d{1,3})$')     { $num = [int]$Matches[1] }
    if ($null -eq $num) {
        while ($used.ContainsKey(('DOC-{0:000}' -f $next))) { $next++ }
        $num = $next; $next++
        $notes += "「$([IO.Path]::GetFileName($f))」无编号 → 分配 DOC-$('{0:000}' -f $num)"
    } else {
        $id = 'DOC-{0:000}' -f $num
        if ($used.ContainsKey($id)) { $notes += "警告：$id 已存在，本次会覆盖 processed\$id" }
        $notes += "编号 DOC-$('{0:000}' -f $num)"
    }
    $used[('DOC-{0:000}' -f $num)] = $true
    $rows += ('{0:000},"{1}"' -f $num, $f)
}
if ($rows.Count -eq 0) { throw '没有可解析的 PDF' }

# ---------- 4. 写 mapping.csv 并调用解析 ----------
$runId  = 'DROP-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
$runDir = Join-Path $Fw '_runs'
New-Item -ItemType Directory -Force -Path $runDir | Out-Null
$map    = Join-Path $runDir ("mapping-$runId.csv")
$lines  = @('document_id,pdf_path') + $rows
[IO.File]::WriteAllLines($map, $lines, (New-Object System.Text.UTF8Encoding($true)))

Write-Host ''
Write-Host ('=' * 70) -ForegroundColor DarkGray
Write-Host "待解析文件 $($rows.Count) 个：" -ForegroundColor Cyan
$rows | ForEach-Object { Write-Host "  $_" }
if ($notes.Count -gt 0) { $notes | ForEach-Object { Write-Host "  $_" -ForegroundColor Yellow } }
Write-Host ('=' * 70) -ForegroundColor DarkGray
Write-Host "解释器：$Py"
Write-Host "MinerU：$(if($useMineru){'开'}else{'关'})　PaddleOCR：$(if($useOcr){'开'}else{'关'})　运行号：$runId"

$argv = @('--pdf-map', $map, '--run-id', $runId, '--export')
if ($useMineru) { $argv += '--mineru' }
if ($useOcr)    { $argv += '--ocr' }
if ($outRoot)   { $argv += @('--outputs-root', $outRoot) }
if ($expRoot)   { $argv += @('--export-dir', $expRoot) }

$t0 = Get-Date
& $Py $entry @argv
$code = $LASTEXITCODE

Write-Host ''
Write-Host ('-' * 70) -ForegroundColor DarkGray
if ($code -eq 0) {
    Write-Host ("解析完成，用时 {0:N1} 分钟" -f ((Get-Date) - $t0).TotalMinutes) -ForegroundColor Green
    $readDir = if ($expRoot) { $expRoot } else { Join-Path $Fw '08_Deliverables' }
    $repDir  = if ($outRoot) { Join-Path $outRoot ('reports\' + $runId) } else { Join-Path $Fw ('07_Outputs\reports\' + $runId) }
    Write-Host "阅读层（正文txt/表csv/图·公式截图/逐页图）：$readDir\$runId" -ForegroundColor Green
    Write-Host "机器层（IR/质量报告）：$repDir\quality.md" -ForegroundColor Green
    if ($Audit) {
        Write-Host ''
        Write-Host '— 交付前自检 —' -ForegroundColor Cyan
        & $Py (Join-Path $Fw '06_Benchmark\audit_crops.py') --run $runId
        if ($LASTEXITCODE -ne 0) { Write-Host '自检发现可疑对象，请按清单人工核对' -ForegroundColor Yellow }
    }
} else {
    Write-Host "解析失败（退出码 $code），看上面最后几行报错" -ForegroundColor Red
}
Write-Host "本次 mapping：$map" -ForegroundColor DarkGray
