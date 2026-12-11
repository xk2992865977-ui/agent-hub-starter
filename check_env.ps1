# Agent Hub 本机环境与工作流自检脚本（Windows）
# 说明：
#   1. 100% 只读检测，绝不自动下载或修改任何系统配置，避免重复下载已有程序；
#   2. 自检全部正常完成后，会自动删除本目录内的一次性自检脚本（check_env.ps1 / check_env.sh），保持仓库整洁；
#   3. 如需调试保留自检脚本，请加参数：-Keep
param(
    [switch]$Keep
)

$ErrorActionPreference = "Continue"
$HubRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$SelfPath = $MyInvocation.MyCommand.Path
$selfCheckPassed = $true

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Agent Hub 本机环境与工作流自检（只读 · 完成后自动清理）" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

function Find-Exe {
    param([string[]]$Names)
    foreach ($n in $Names) {
        $cmd = Get-Command $n -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    return $null
}

function Test-RealPython {
    param([string]$ExePath)
    if (-not $ExePath -or -not (Test-Path -LiteralPath $ExePath)) { return $false }
    if ($ExePath -match "WindowsApps\\python") { return $false }
    try {
        $out = (& $ExePath --version 2>&1) -join " "
        return ($LASTEXITCODE -eq 0 -and $out -match "Python\s+\d+")
    } catch {
        return $false
    }
}

# 1. 检测 Python（PATH + 常见安装目录/Conda，排除 Microsoft Store 假桩）
Write-Host "`n[1/6] Python 与常用脚本依赖" -ForegroundColor Yellow
$pyExe = $null
foreach ($cand in @("python", "python3", "py")) {
    $c = Get-Command $cand -ErrorAction SilentlyContinue
    if ($c -and (Test-RealPython $c.Source)) {
        $pyExe = $c.Source
        break
    }
}

$extraPyPaths = @()
$scanDirs = @(
    "$env:LOCALAPPDATA\Programs\Python\Python*\python.exe",
    "$env:APPDATA\uv\python\*\python.exe",
    "$env:USERPROFILE\miniforge3\python.exe",
    "$env:USERPROFILE\miniconda3\python.exe",
    "$env:USERPROFILE\anaconda3\python.exe",
    "C:\ProgramData\miniforge3\python.exe",
    "C:\ProgramData\miniconda3\python.exe",
    "C:\ProgramData\anaconda3\python.exe",
    "C:\Python*\python.exe"
)
foreach ($pat in $scanDirs) {
    Get-Item $pat -ErrorAction SilentlyContinue | ForEach-Object {
        if (Test-RealPython $_.FullName) { $extraPyPaths += $_.FullName }
    }
}

if ($pyExe) {
    $pyVer = ((& $pyExe --version 2>&1) -join " ").Trim()
    Write-Host "  [已装 - 无需重下] Python: $pyVer ($pyExe)" -ForegroundColor Green
} elseif ($extraPyPaths.Count -gt 0) {
    $pyExe = $extraPyPaths[0]
    $pyVer = ((& $pyExe --version 2>&1) -join " ").Trim()
    Write-Host "  [已装但未加 PATH - 无需重下] 检测到本机已有 Python: $pyVer ($pyExe)" -ForegroundColor Cyan
    Write-Host "    -> 可直接复用此解释器或将其目录加入 PATH，无需重新下载安装包。" -ForegroundColor DarkGray
} else {
    Write-Host "  [未检测到] Python 3（仅在使用脚本功能时需要，建议安装 Python 3.11+ 或 Miniforge）" -ForegroundColor Yellow
}

$storePyAlias = Get-Command python -ErrorAction SilentlyContinue
if ($storePyAlias -and ($storePyAlias.Source -match "WindowsApps\\python")) {
    Write-Host "  [注意 - 假别名占坑] 系统默认 python 指向 Windows 应用商店占位符 ($($storePyAlias.Source))" -ForegroundColor Yellow
    Write-Host "    -> 建议：开始菜单搜「管理应用执行别名」，关掉 python.exe 与 python3.exe，避免 AI 终端执行 python 时静默退出码 1。" -ForegroundColor DarkYellow
}

$condaExe = Find-Exe @("conda")
if ($condaExe) {
    Write-Host "  [已装 - 无需重下] Conda: $condaExe" -ForegroundColor Green
}

$missingPaper = @()
$missingPpt = @()
if ($pyExe) {
    $checkCode = @'
import importlib.util, json
mods = {
    "PIL": "pillow",
    "fitz": "pymupdf",
    "pdfplumber": "pdfplumber",
    "pypdf": "pypdf",
    "pptx": "python-pptx",
    "xlsxwriter": "xlsxwriter",
    "numpy": "numpy",
    "matplotlib": "matplotlib",
}
res = {k: (importlib.util.find_spec(k) is not None) for k in mods}
print(json.dumps(res))
'@
    try {
        $raw = ($checkCode | & $pyExe -B - 2>$null) -join "`n"
        $pkgState = $raw | ConvertFrom-Json

        $hasPdfText = ($pkgState.fitz -or $pkgState.pdfplumber -or $pkgState.pypdf)
        Write-Host "  - plasmid-cloning（分子克隆/引物设计/SnapGene图谱）: 纯 Python 标准库零依赖，已可直接运行！" -ForegroundColor Green
        Write-Host "  - sequencing-order（通用测序送样填表：内置生工 Sanger+KBSeq 双空白模板，支持任意公司模板）: 纯 Python 标准库零依赖，已可直接运行！" -ForegroundColor Green

        if ($pkgState.PIL -and $hasPdfText) {
            Write-Host "  - paper-reading（文献 PDF 切图）: [已就绪]" -ForegroundColor Green
        } else {
            if (-not $pkgState.PIL) { $missingPaper += "pillow" }
            if (-not $hasPdfText)   { $missingPaper += "pymupdf" }
            Write-Host "  - paper-reading（文献 PDF 切图）: [按需补装] 缺: $($missingPaper -join ', ')" -ForegroundColor DarkYellow
        }

        if ($pkgState.pptx -and $pkgState.PIL) {
            Write-Host "  - group-meeting-ppt（PPT 生成）: [已就绪]" -ForegroundColor Green
        } else {
            if (-not $pkgState.pptx) { $missingPpt += "python-pptx" }
            if (-not $pkgState.PIL)  { $missingPpt += "pillow" }
            Write-Host "  - group-meeting-ppt（PPT 生成）: [按需补装] 缺: $($missingPpt -join ', ')" -ForegroundColor DarkYellow
        }
    } catch {
        Write-Host "  [提示] 无法通过 $pyExe 检测已装 Python 包，可手动检查。" -ForegroundColor DarkGray
    }
}

# 2. 检测 Node.js / uv / Git（MCP 与版本管理依赖）
Write-Host "`n[2/6] Node.js / uv / Git（MCP 与同步工具）" -ForegroundColor Yellow
$nodeExe = Find-Exe @("node")
$nodeMajor = 0
if ($nodeExe) {
    $nodeVer = ((& $nodeExe -v 2>&1) -join " ").Trim()
    if ($nodeVer -match '^v(\d+)') { $nodeMajor = [int]$Matches[1] }
    if ($nodeMajor -ge 20) {
        Write-Host "  [已装 - 无需重下] Node.js: $nodeVer ($nodeExe) -> 满足 Illustrator MCP (>=20)" -ForegroundColor Green
    } else {
        Write-Host "  [版本偏低] Node.js: $nodeVer ($nodeExe) -> 如需使用 Illustrator MCP 建议升级至 Node 20+" -ForegroundColor DarkYellow
    }
} else {
    Write-Host "  [未检测到] Node.js（仅在启用 Illustrator MCP 时需要，要求 Node 20+）" -ForegroundColor DarkYellow
}

$uvxExe = Find-Exe @("uvx", "uv")
if ($uvxExe) {
    $uvVer = ((& $uvxExe --version 2>&1) -join " ").Trim()
    Write-Host "  [已装 - 无需重下] uv/uvx: $uvVer ($uvxExe) -> 满足 PowerPoint MCP" -ForegroundColor Green
} else {
    Write-Host "  [未检测到] uv/uvx（仅在启用 office-powerpoint-mcp 时按需安装：pip install uv）" -ForegroundColor DarkGray
}

$gitExe = Find-Exe @("git")
if ($gitExe) {
    $gitVer = ((& $gitExe --version 2>&1) -join " ").Trim()
    Write-Host "  [已装 - 无需重下] Git: $gitVer" -ForegroundColor Green
} else {
    Write-Host "  [未检测到] Git（可选；如需用私有 Git 多电脑同步 agent-hub 时再安装）" -ForegroundColor DarkGray
}

# 3. 检测本地专业软件（Adobe Illustrator / PowerPoint / LibreOffice / R）
Write-Host "`n[3/6] 本机科研与绘图软件（有则直接联动，无则按需跳过）" -ForegroundColor Yellow

$aiPaths = @()
foreach ($drv in @("C", "D", "E", "F")) {
    Get-Item "${drv}:\Program Files\Adobe\Adobe Illustrator*\Support Files\Contents\Windows\Illustrator.exe" -ErrorAction SilentlyContinue | ForEach-Object { $aiPaths += $_.FullName }
}
try {
    $regAi = (Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\Illustrator.exe" -ErrorAction SilentlyContinue).'(default)'
    if ($regAi -and (Test-Path -LiteralPath $regAi) -and ($aiPaths -notcontains $regAi)) { $aiPaths += $regAi }
} catch {}
if ($aiPaths.Count -gt 0) {
    Write-Host "  [已装 - 无需重下] Adobe Illustrator: $($aiPaths[0])" -ForegroundColor Green
} else {
    Write-Host "  [未检测到] Adobe Illustrator（如日常不用 AI 矢量作图，无需安装，跳过 Illustrator MCP 即可）" -ForegroundColor DarkGray
}

$pptFound = $null
foreach ($p in @(
    "C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE",
    "C:\Program Files (x86)\Microsoft Office\root\Office16\POWERPNT.EXE",
    "C:\Program Files\Microsoft Office\Office16\POWERPNT.EXE"
)) {
    if (Test-Path -LiteralPath $p) { $pptFound = $p; break }
}
$soffice = Find-Exe @("soffice")
if ($pptFound) {
    Write-Host "  [已装 - 无需重下] Microsoft PowerPoint: $pptFound（支持 PPT 逐页视觉质检）" -ForegroundColor Green
} elseif ($soffice) {
    Write-Host "  [已装 - 无需重下] LibreOffice: $soffice（支持 PPT 转图质检）" -ForegroundColor Green
} else {
    Write-Host "  [未检测到] Microsoft PowerPoint / LibreOffice（仅做 PPT 逐页渲染质检时需要其一）" -ForegroundColor DarkGray
}

$rExe = Find-Exe @("Rscript")
if (-not $rExe) {
    foreach ($pat in @(
        "$env:USERPROFILE\R\*\bin\Rscript.exe",
        "C:\Program Files\R\*\bin\Rscript.exe",
        "D:\Program Files\R\*\bin\Rscript.exe",
        "E:\R\*\bin\Rscript.exe"
    )) {
        $hit = Get-Item $pat -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1
        if ($hit) { $rExe = $hit.FullName; break }
    }
}
if ($rExe) {
    Write-Host "  [已装 - 无需重下] Rscript: $rExe（可按需启用 r-mcptools）" -ForegroundColor Green
    $rPkgCheck = ((& $rExe -e "cat(requireNamespace('mcptools', quietly=TRUE), requireNamespace('btw', quietly=TRUE))" 2>$null) -join " ").Trim()
    if ($rPkgCheck -match "TRUE\s+TRUE") {
        Write-Host "    -> R 包 mcptools 与 btw 均已安装！" -ForegroundColor Green
    } else {
        Write-Host "    -> 如需启用 R MCP，在 R 中按需安装：install.packages(c('mcptools', 'btw'))" -ForegroundColor DarkGray
    }
} else {
    Write-Host "  [未检测到] R 语言（仅需用 R/ggplot2 联动 AI 时才需要，不用可直接忽略）" -ForegroundColor DarkGray
}

# 4. 检测已安装的 AI 客户端
Write-Host "`n[4/6] 已安装的 AI 客户端（将由 link_skills.ps1 自动挂载）" -ForegroundColor Yellow
$clients = @(
    @{ Name = "Antigravity"; Path = "$env:USERPROFILE\.gemini" },
    @{ Name = "Codex / GPT"; Path = "$env:USERPROFILE\.codex" },
    @{ Name = "Claude Code"; Path = "$env:USERPROFILE\.claude" },
    @{ Name = "DSH NEXT";    Path = "$env:USERPROFILE\.dsh" }
)
$foundClient = $false
foreach ($cl in $clients) {
    if (Test-Path -LiteralPath $cl.Path) {
        Write-Host "  [已检测到] $($cl.Name) ($($cl.Path))" -ForegroundColor Green
        $foundClient = $true
    }
}
if (-not $foundClient) {
    Write-Host "  [提示] 暂未检测到常见 AI 客户端配置目录，请先安装并打开一次你的 AI 客户端后再跑 link_skills.ps1。" -ForegroundColor Yellow
}

# 5. hub-sync 极速发现脚本连通性自检
Write-Host "`n[5/6] Agent Hub 极速接力引擎（hub-sync/discover.py）自检" -ForegroundColor Yellow
$discoverPy = Join-Path $HubRoot "hub-sync\discover.py"
if (-not (Test-Path -LiteralPath $discoverPy)) {
    Write-Host "  [异常] 缺少 hub-sync\discover.py，请检查解压是否完整！" -ForegroundColor Red
    $selfCheckPassed = $false
} elseif ($pyExe) {
    try {
        $discJson = (& $pyExe -B $discoverPy --root $HubRoot --format json --no-cwd 2>&1) -join "`n"
        if ($LASTEXITCODE -eq 0) {
            $parsedDisc = $discJson | ConvertFrom-Json
            $warnCnt = @($parsedDisc.warnings).Count
            Write-Host "  [通过] hub-sync 发现引擎运行正常（已识别 $($parsedDisc.project_count) 个课题，耗时 $($parsedDisc.elapsed_ms) ms，警告 $warnCnt 条）" -ForegroundColor Green
            $toolsJson = (& $pyExe -B $discoverPy --root $HubRoot --mode tools --format json --no-cwd 2>&1) -join "`n"
            if ($LASTEXITCODE -eq 0) {
                $parsedTools = $toolsJson | ConvertFrom-Json
                Write-Host "  [通过] _tools/ 统一工具路由就绪（已识别 $($parsedTools.tool_count) 个按需工具，耗时 $($parsedTools.elapsed_ms) ms）" -ForegroundColor Green
            }
            if ($warnCnt -gt 0) {
                foreach ($w in $parsedDisc.warnings) {
                    Write-Host "    ! [$($w.code)] $($w.path): $($w.message)" -ForegroundColor DarkYellow
                }
            }
        } else {
            Write-Host "  [异常] hub-sync/discover.py 返回非零状态：$discJson" -ForegroundColor Red
            $selfCheckPassed = $false
        }
    } catch {
        Write-Host "  [异常] 无法校验 hub-sync/discover.py：$($_.Exception.Message)" -ForegroundColor Red
        $selfCheckPassed = $false
    }
} else {
    Write-Host "  [跳过] 本机未装 Python，待安装 Python 后即可启用 hub-sync 毫秒级脚本加速。" -ForegroundColor DarkGray
}

# 6. 下一步建议汇总
Write-Host "`n[6/6] 下一步建议（已有程序请跳过，只补缺项）" -ForegroundColor Cyan
$allMissingPip = @($missingPaper + $missingPpt) | Select-Object -Unique
if ($pyExe -and $allMissingPip.Count -gt 0) {
    Write-Host "  * 若需使用文献切图或 PPT 脚本，仅补充安装缺失包即可（不重装已有包）：" -ForegroundColor White
    Write-Host "    pip install $($allMissingPip -join ' ')" -ForegroundColor Gray
} elseif ($pyExe) {
    Write-Host "  * 常用 Python 依赖均已就绪，无需额外 pip install！" -ForegroundColor Green
}
Write-Host "  * 第一步（必做）：运行 .\link_skills.ps1 将工作流一键挂载到 AI 客户端" -ForegroundColor White
Write-Host "  * 第二步（按需）：如需 Illustrator / PowerPoint / R 等 MCP，运行 .\mcp\setup_mcp.ps1" -ForegroundColor White
Write-Host "  * 第三步（开工）：打开 AI 客户端，输入「接力」创建你的第一个课题，输入「工具」打开科研工具箱！" -ForegroundColor White
Write-Host "    （生工测序表等专项工具无需预先配置，等你真正用到时再按需告知目录即可）" -ForegroundColor DarkGray

# 自检完成后自动安全清理一次性自检脚本（三重护栏：未指定 -Keep + 自检通过 + 位于含 AGENTS.md 的根目录）
$agentsMd = Join-Path $HubRoot "AGENTS.md"
if (-not $Keep -and $selfCheckPassed -and (Test-Path -LiteralPath $agentsMd)) {
    $cleanupTargets = @(
        (Join-Path $HubRoot "check_env.sh"),
        $SelfPath
    ) | Select-Object -Unique

    $removed = @()
    $deferred = @()
    foreach ($f in $cleanupTargets) {
        if (Test-Path -LiteralPath $f) {
            try {
                Remove-Item -LiteralPath $f -Force -ErrorAction Stop
                $removed += (Split-Path -Leaf $f)
            } catch {
                $deferred += $f
            }
        }
    }
    foreach ($f in $deferred) {
        try {
            $escaped = $f.Replace('"', '""')
            Start-Process -FilePath "cmd.exe" -ArgumentList "/c ping -n 2 127.0.0.1 >nul & del /f /q `"$escaped`"" -WindowStyle Hidden
            $removed += ((Split-Path -Leaf $f) + "（后台清理）")
        } catch {}
    }
    if ($removed.Count -gt 0) {
        Write-Host "`n[已自动清理] 自检全部完成，已自动删除一次性自检程序：$($removed -join '、')。" -ForegroundColor Green
    }
} elseif (-not $selfCheckPassed) {
    Write-Host "`n[保留脚本] 检测到自检异常，已保留自检脚本以便排查后重试。" -ForegroundColor Yellow
    exit 1
} elseif ($Keep) {
    Write-Host "`n[已保留] 已指定 -Keep，未删除自检脚本。" -ForegroundColor DarkGray
}
