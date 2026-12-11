# Agent Hub 常用科研 MCP 按需配置脚本（Windows）
# 原则：先自检本机已有软件，绝不重复下载安装；仅按用户勾选将配置安全合并写入，写入前自动备份，且保留原文件所有顶层字段。
param(
    [switch]$DryRun,
    [string[]]$Select = @()
)

$ErrorActionPreference = "Stop"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Agent Hub 常用科研 MCP 按需配置向导（先自检 · 不覆盖旧配置）" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
if ($DryRun) {
    Write-Host "  [预演模式 -DryRun] 仅检测环境并展示将要生成的配置，不修改任何磁盘文件。" -ForegroundColor Magenta
}

function Find-Exe {
    param([string[]]$Names)
    foreach ($n in $Names) {
        $c = Get-Command $n -ErrorAction SilentlyContinue
        if ($c) { return $c.Source }
    }
    return $null
}

# 1. 自检三大 MCP 所需本机环境
$nodeExe = Find-Exe @("node")
$nodeMajor = 0
if ($nodeExe) {
    $nv = ((& $nodeExe -v 2>&1) -join " ").Trim()
    if ($nv -match '^v(\d+)') { $nodeMajor = [int]$Matches[1] }
}

$aiExe = $null
foreach ($drv in @("C", "D", "E", "F")) {
    $hit = Get-Item "${drv}:\Program Files\Adobe\Adobe Illustrator*\Support Files\Contents\Windows\Illustrator.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($hit) { $aiExe = $hit.FullName; break }
}
if (-not $aiExe) {
    try {
        $regAi = (Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\Illustrator.exe" -ErrorAction SilentlyContinue).'(default)'
        if ($regAi -and (Test-Path -LiteralPath $regAi)) { $aiExe = $regAi }
    } catch {}
}

$uvxExe = Find-Exe @("uvx")
$rExe = Find-Exe @("Rscript")
if (-not $rExe) {
    foreach ($pat in @("$env:USERPROFILE\R\*\bin\Rscript.exe", "C:\Program Files\R\*\bin\Rscript.exe", "D:\Program Files\R\*\bin\Rscript.exe", "E:\R\*\bin\Rscript.exe")) {
        $hit = Get-Item $pat -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1
        if ($hit) { $rExe = $hit.FullName; break }
    }
}

$rPkgsOk = $false
if ($rExe) {
    $chk = ((& $rExe -e "cat(requireNamespace('mcptools', quietly=TRUE), requireNamespace('btw', quietly=TRUE))" 2>$null) -join " ").Trim()
    if ($chk -match "TRUE\s+TRUE") { $rPkgsOk = $true }
}

# 2. 展示状态与可选项
Write-Host "`n本机 MCP 依赖自检结果：" -ForegroundColor Yellow

$aiReady = ($nodeMajor -ge 20) -and ($null -ne $aiExe)
Write-Host ("  [1] illustrator（Adobe Illustrator 矢量作图）: " + $(if ($aiReady) { "[就绪] Node v$nodeMajor + 已检测到 Illustrator" } else { "[条件未齐] 需 Node >= 20 (当前: v$nodeMajor) 且已装 Adobe Illustrator" })) -ForegroundColor $(if ($aiReady) { "Green" } else { "DarkYellow" })

$pptReady = ($null -ne $uvxExe)
Write-Host ("  [2] office-powerpoint-mcp（可编辑 PPTX 操作）: " + $(if ($pptReady) { "[就绪] 已检测到 uvx ($uvxExe)" } else { "[条件未齐] 未检测到 uvx（已有 Python 时运行 pip install uv 即可）" })) -ForegroundColor $(if ($pptReady) { "Green" } else { "DarkYellow" })

$rReady = ($null -ne $rExe) -and $rPkgsOk
$rMsg = if ($rReady) {
    "[就绪] 已检测到 Rscript ($rExe) 且 mcptools/btw 已安装"
} elseif ($rExe) {
    "[缺 R 包] 已检测到 Rscript ($rExe)，在 R 中运行 install.packages(c('mcptools','btw')) 后即可启用"
} else {
    "[未装 R] 如不用 R 作图直接跳过即可"
}
Write-Host ("  [3] r-mcptools（R / ggplot2 科研作图，可选） : $rMsg") -ForegroundColor $(if ($rReady) { "Green" } else { "DarkGray" })

# 3. 确定要配置的条目
$chosen = @()
if ($Select.Count -gt 0) {
    $chosen = $Select
} elseif ($DryRun) {
    if ($aiReady)  { $chosen += "illustrator" }
    if ($pptReady) { $chosen += "office-powerpoint-mcp" }
    if ($rReady)   { $chosen += "r-mcptools" }
    Write-Host "`n[DryRun] 自动按当前本机已就绪项预演：$($chosen -join ', ')" -ForegroundColor Magenta
} else {
    Write-Host "`n请输入要配置的编号（逗号分隔，例如 1,2；直接回车跳过退出）：" -ForegroundColor Cyan
    $ans = Read-Host "选择"
    if ([string]::IsNullOrWhiteSpace($ans)) {
        Write-Host "已取消，未做任何修改。" -ForegroundColor DarkGray
        exit 0
    }
    foreach ($tok in ($ans -split '[,，\s]+')) {
        switch ($tok.Trim()) {
            "1" { $chosen += "illustrator" }
            "2" { $chosen += "office-powerpoint-mcp" }
            "3" { $chosen += "r-mcptools" }
        }
    }
}

$chosen = @($chosen | Select-Object -Unique)
if ($chosen.Count -eq 0) {
    Write-Host "未选中任何 MCP（或当前无已就绪项），未做任何修改。" -ForegroundColor DarkGray
    exit 0
}

# 4. 组装标准 MCP 配置（绝不硬编码他人路径，全部使用本机实测路径或通用命令）
$newServers = [ordered]@{}
foreach ($name in $chosen) {
    if ($name -eq "illustrator") {
        $newServers["illustrator"] = [ordered]@{
            type    = "stdio"
            command = "cmd"
            args    = @("/c", "npx", "-y", "illustrator-mcp-server@1.14.0")
            env     = [ordered]@{
                ILLUSTRATOR_MCP_NO_UPDATE_CHECK = "1"
            }
        }
    } elseif ($name -eq "office-powerpoint-mcp") {
        $cmdUvx = if ($uvxExe) { $uvxExe } else { "uvx" }
        $newServers["office-powerpoint-mcp"] = [ordered]@{
            type    = "stdio"
            command = $cmdUvx
            args    = @("--with", "mcp<2", "--from", "office-powerpoint-mcp-server==2.0.7", "ppt_mcp_server")
            env     = [ordered]@{}
        }
    } elseif ($name -eq "r-mcptools") {
        $cmdR = if ($rExe) { $rExe } else { "Rscript" }
        $newServers["r-mcptools"] = [ordered]@{
            type    = "stdio"
            command = $cmdR
            args    = @("-e", "mcptools::mcp_server(tools = list(btw::btw_tool_run_r, btw::btw_tool_env_describe_environment, btw::btw_tool_docs_help_page))")
            env     = [ordered]@{}
        }
    }
}

# 5. 安全合并写入 Antigravity (~/.gemini/config/mcp_config.json)，保留所有原有顶层字段
$geminiRoot = Join-Path $env:USERPROFILE ".gemini"
$mcpJsonPath = Join-Path $geminiRoot "config\mcp_config.json"

if (Test-Path -LiteralPath $geminiRoot) {
    $outObj = [ordered]@{}
    $existing = [ordered]@{}
    $parseOk = $true
    if (Test-Path -LiteralPath $mcpJsonPath) {
        $rawText = Get-Content -LiteralPath $mcpJsonPath -Raw -Encoding UTF8
        if (-not [string]::IsNullOrWhiteSpace($rawText)) {
            try {
                $parsed = $rawText | ConvertFrom-Json
                foreach ($topProp in $parsed.PSObject.Properties) {
                    if ($topProp.Name -eq "mcpServers" -and $null -ne $topProp.Value) {
                        foreach ($prop in $topProp.Value.PSObject.Properties) {
                            $existing[$prop.Name] = $prop.Value
                        }
                    } else {
                        $outObj[$topProp.Name] = $topProp.Value
                    }
                }
            } catch {
                Write-Host "`n[错误] 现有 $mcpJsonPath JSON 格式异常，已终止写入以免覆盖原配置：$($_.Exception.Message)" -ForegroundColor Red
                $parseOk = $false
            }
        }
    }

    if ($parseOk) {
        $added = @()
        foreach ($k in $newServers.Keys) {
            if ($existing.Contains($k)) {
                Write-Host "  [跳过已有] Antigravity mcp_config.json 已包含 '$k'，保留原配置不覆盖。" -ForegroundColor DarkGray
            } else {
                $existing[$k] = $newServers[$k]
                $added += $k
            }
        }

        if ($added.Count -gt 0) {
            $outObj["mcpServers"] = $existing
            $jsonOut = ($outObj | ConvertTo-Json -Depth 10) -replace '\\u003c', '<' -replace '\\u003e', '>'
            if ($DryRun) {
                Write-Host "`n[DryRun] 将向 $mcpJsonPath 增量添加：$($added -join ', ')" -ForegroundColor Magenta
                Write-Host $jsonOut -ForegroundColor Gray
            } else {
                New-Item -ItemType Directory -Force -Path (Split-Path $mcpJsonPath) | Out-Null
                if (Test-Path -LiteralPath $mcpJsonPath) {
                    $bak = "$mcpJsonPath.bak-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
                    Copy-Item -LiteralPath $mcpJsonPath -Destination $bak -Force
                    Write-Host "  [已自动备份] $bak" -ForegroundColor DarkGray
                }
                [System.IO.File]::WriteAllText($mcpJsonPath, $jsonOut + "`n", [System.Text.UTF8Encoding]::new($false))
                Write-Host "  [已写入 Antigravity] $mcpJsonPath（新增：$($added -join ', ')）" -ForegroundColor Green
                Write-Host "  -> 请重启 Antigravity 使新 MCP 生效。" -ForegroundColor Cyan
            }
        }
    }
} else {
    Write-Host "`n[提示] 未检测到 Antigravity (~/.gemini)，下面直接输出标准 JSON 片段供你粘贴到其他 AI 客户端：" -ForegroundColor Yellow
    Write-Host (([ordered]@{ mcpServers = $newServers }) | ConvertTo-Json -Depth 10) -ForegroundColor Gray
}

# 6. 若本机装了 Codex，附带打印 TOML 片段（避免贸然改动复杂 toml）
if (Test-Path -LiteralPath (Join-Path $env:USERPROFILE ".codex")) {
    Write-Host "`n[附] 若你在 Codex 中使用，可按需将以下片段追加至 ~/.codex/config.toml（勿重复添加已有项）：" -ForegroundColor Cyan
    foreach ($k in $newServers.Keys) {
        $srv = $newServers[$k]
        $argsToml = ($srv.args | ForEach-Object { '"' + ($_ -replace '\\', '\\' -replace '"', '\"') + '"' }) -join ', '
        $cmdToml = $srv.command -replace '\\', '\\'
        Write-Host ""
        Write-Host "[mcp_servers.$k]" -ForegroundColor Gray
        Write-Host "command = `"$cmdToml`"" -ForegroundColor Gray
        Write-Host "args = [$argsToml]" -ForegroundColor Gray
        if ($srv.env.Count -gt 0) {
            Write-Host "[mcp_servers.$k.env]" -ForegroundColor Gray
            foreach ($ek in $srv.env.Keys) {
                Write-Host "$ek = `"$($srv.env[$ek])`"" -ForegroundColor Gray
            }
        }
    }
}

Write-Host "`n提示：详细使用说明与 Illustrator 科研作图避坑备忘请见 .\mcp\README.md" -ForegroundColor DarkGray
