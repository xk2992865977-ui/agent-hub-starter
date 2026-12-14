# 将 agent-hub 总控路由（hub-sync）一键联接到本机已安装的 AI 客户端
# 说明：
#   1. 默认采用「单入口精简挂载」：全局仅常驻唯一的 hub-sync，所有 _tools/ 技能与课题档案按需通过「工具 / 接力」加载，彻底杜绝提示词膨胀与误触发；
#   2. 自动清理客户端目录中指向本 agent-hub 的历史旧联接（绝不触碰普通文件夹或第三方技能）；
#   3. 如确需兼容旧模式挂载全部一级含 SKILL.md 目录，可加参数：-IncludeAll
param(
    [switch]$IncludeAll
)

$ErrorActionPreference = "Stop"

$HubRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$WorkspaceRoot = Split-Path -Parent $HubRoot
$HubPosix = ($HubRoot -replace "\\", "/").TrimEnd("/")

# 0. 写入全局轻量根指针（~/.config/agent-hub/root），供全局原生插件安装定位个人 agent-hub 仓库
$AgentHubCfgDir = Join-Path (Join-Path $env:USERPROFILE ".config") "agent-hub"
New-Item -ItemType Directory -Force -Path $AgentHubCfgDir | Out-Null
[System.IO.File]::WriteAllText((Join-Path $AgentHubCfgDir "root"), $HubPosix + "`n", [System.Text.UTF8Encoding]::new($false))

# 1. 自动在 agent-hub 平级创建轻便工作区空目录（已存在则保留，绝不覆盖）
Write-Host ">>> 检查平级外部工作目录（大文件不进 agent-hub）" -ForegroundColor Cyan
foreach ($folder in @("00_inbox", "literature", "paper-notes")) {
    $p = Join-Path $WorkspaceRoot $folder
    if (-not (Test-Path -LiteralPath $p)) {
        New-Item -ItemType Directory -Force -Path $p | Out-Null
        Write-Host "  [已创建空目录] $p" -ForegroundColor Green
    } else {
        Write-Host "  [已存在，保留] $p" -ForegroundColor DarkGray
    }
}

# 2. 确定本次要全局挂载的技能目录（默认仅常驻 hub-sync 总路由；-IncludeAll 时挂载所有一级含 SKILL.md 目录）
if ($IncludeAll) {
    $SkillDirs = @(Get-ChildItem -LiteralPath $HubRoot -Directory | Where-Object {
        (-not $_.Name.StartsWith("_")) -and (-not $_.Name.StartsWith(".")) -and ($_.Name -ne "mcp") -and (Test-Path -LiteralPath (Join-Path $_.FullName "SKILL.md"))
    })
} else {
    $hubSyncDir = Join-Path $HubRoot "hub-sync"
    if (Test-Path -LiteralPath (Join-Path $hubSyncDir "SKILL.md")) {
        $SkillDirs = @(Get-Item -LiteralPath $hubSyncDir)
    } else {
        $SkillDirs = @()
    }
}

if ($SkillDirs.Count -eq 0) {
    Write-Host "未在 $HubRoot 下找到可挂载的技能目录（缺少 hub-sync\SKILL.md）。" -ForegroundColor Yellow
    exit 0
}

$DesiredNames = @($SkillDirs | ForEach-Object { $_.Name })

function Get-NormalizedLinkTarget {
    param([System.IO.FileSystemInfo]$Item)
    try {
        $t = $Item.Target
        if ($t -is [System.Array]) { $t = $t[0] }
        if ([string]::IsNullOrWhiteSpace([string]$t)) { return "" }
        $s = ([string]$t) -replace '^\\\\\?\\', ''
        return ($s -replace "\\", "/").TrimEnd("/")
    } catch {
        return ""
    }
}

# 3. 联接到本机检测到的 AI 客户端全局技能目录（通用 .agents 始终同步）
$Targets = @(
    @{ Name = "Antigravity (.gemini)"; Path = (Join-Path $env:USERPROFILE ".gemini\config\skills"); Root = (Join-Path $env:USERPROFILE ".gemini") },
    @{ Name = "Codex / GPT (.codex)";  Path = (Join-Path $env:USERPROFILE ".codex\skills");         Root = (Join-Path $env:USERPROFILE ".codex") },
    @{ Name = "DSH NEXT (.dsh)";       Path = (Join-Path $env:USERPROFILE ".dsh\skills");           Root = (Join-Path $env:USERPROFILE ".dsh") },
    @{ Name = "Claude Code (.claude)"; Path = (Join-Path $env:USERPROFILE ".claude\skills");        Root = (Join-Path $env:USERPROFILE ".claude") },
    @{ Name = "通用 Agent (.agents)";  Path = (Join-Path $env:USERPROFILE ".agents\skills");        AlwaysCreate = $true }
)

foreach ($target in $Targets) {
    if (-not $target.AlwaysCreate -and -not (Test-Path -LiteralPath $target.Root)) {
        Write-Host "[跳过未安装客户端] $($target.Name)" -ForegroundColor DarkGray
        continue
    }

    $targetRoot = $target.Path
    New-Item -ItemType Directory -Force -Path $targetRoot | Out-Null
    Write-Host "`n>>> 正在挂载到 $($target.Name): $targetRoot" -ForegroundColor Cyan

    # 清理指向本 agent-hub 内部的历史旧联接（含已迁移至 _tools/core/ 的旧工具与旧课题联接；绝不碰第三方技能或普通目录）
    Get-ChildItem -LiteralPath $targetRoot -Force -ErrorAction SilentlyContinue | ForEach-Object {
        if ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            if ($DesiredNames -notcontains $_.Name) {
                $normTarget = Get-NormalizedLinkTarget $_
                if ($normTarget -and (($normTarget -ieq $HubPosix) -or ($normTarget.ToLower().StartsWith($HubPosix.ToLower() + "/")))) {
                    $_.Delete()
                    Write-Host "  [已清理旧联接] $($_.Name) -> $normTarget" -ForegroundColor DarkGray
                }
            }
        }
    }

    foreach ($dir in $SkillDirs) {
        $linkPath = Join-Path $targetRoot $dir.Name
        $sourcePath = $dir.FullName

        # 使用 Get-Item 检查是否存在（兼容断链 ReparsePoint）
        $existingItem = $null
        try { $existingItem = Get-Item -LiteralPath $linkPath -Force -ErrorAction Stop } catch {}
        if ($null -ne $existingItem) {
            if ($existingItem.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                $existingItem.Delete()
            } else {
                Write-Host "  [跳过] $($dir.Name) 已存在普通文件夹，请手动确认。" -ForegroundColor Yellow
                continue
            }
        }

        # 使用原生 PowerShell Junction，避免 cmd /c 特殊字符注入且无需管理员权限
        New-Item -ItemType Junction -Path $linkPath -Target $sourcePath | Out-Null
        Write-Host "  [已关联] $($dir.Name) -> $sourcePath" -ForegroundColor Green
    }
}

# 探测本机可用的真实 Python（避开 Windows 应用商店占位别名）
$pyCmd = $null
foreach ($cand in @("python", "python3")) {
    $c = Get-Command $cand -ErrorAction SilentlyContinue
    if ($c -and ($c.Source -notmatch "WindowsApps\\python")) {
        $pyCmd = $cand
        break
    }
}
if (-not $pyCmd) {
    foreach ($pat in @("$env:LOCALAPPDATA\Programs\Python\Python*\python.exe", "$env:APPDATA\uv\python\*\python.exe", "$env:USERPROFILE\miniforge3\python.exe", "$env:USERPROFILE\miniconda3\python.exe")) {
        $hit = Get-Item $pat -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($hit) {
            $pyPosix = $hit.FullName -replace "\\", "/"
            # 仅在路径无空格时直接注册，避免 Windows cmd /c 内嵌引号转义异常
            if ($pyPosix -notmatch "\s") {
                $pyCmd = $pyPosix
                break
            }
        }
    }
}

$HookPy = Join-Path $HubRoot "hub-sync\hook.py"

# 4. 若检测到 Antigravity (.gemini)，安全更新 skills.json、默认中文规则与 hooks.json
$GeminiBase = Join-Path $env:USERPROFILE ".gemini"
if (Test-Path -LiteralPath $GeminiBase) {
    $GeminiConfigDir = Join-Path $GeminiBase "config"
    New-Item -ItemType Directory -Force -Path $GeminiConfigDir | Out-Null
    $SkillsJsonPath = Join-Path $GeminiConfigDir "skills.json"

    $cfg = $null
    if (Test-Path -LiteralPath $SkillsJsonPath) {
        $rawJson = Get-Content -LiteralPath $SkillsJsonPath -Raw -Encoding UTF8
        if ([string]::IsNullOrWhiteSpace($rawJson)) {
            $cfg = [PSCustomObject]@{ entries = @() }
        } else {
            try {
                $cfg = $rawJson | ConvertFrom-Json
            } catch {
                Write-Host "`n[警告] $SkillsJsonPath JSON 格式异常，已跳过写入以免破坏原文件：$($_.Exception.Message)" -ForegroundColor Yellow
                $cfg = $null
            }
        }
    } elseif ($IncludeAll) {
        $cfg = [PSCustomObject]@{ entries = @() }
    }

    if ($null -ne $cfg) {
        $entryList = [System.Collections.Generic.List[object]]::new()
        if ($null -ne $cfg.PSObject.Properties["entries"] -and $null -ne $cfg.entries) {
            foreach ($e in @($cfg.entries)) {
                $entryList.Add($e)
            }
        }

        if ($IncludeAll) {
            $exists = $false
            foreach ($e in $entryList) {
                if ($null -ne $e -and ($e.PSObject.Properties["path"]) -and (([string]$e.path).TrimEnd("/") -ieq $HubPosix)) {
                    $exists = $true
                    break
                }
            }
            if (-not $exists) {
                $entryList.Add([PSCustomObject]@{
                    path    = $HubPosix
                    exclude = @("_.*", "mcp")
                })
                if ($null -ne $cfg.PSObject.Properties["entries"]) {
                    $cfg.entries = @($entryList)
                } else {
                    $cfg | Add-Member -NotePropertyName entries -NotePropertyValue @($entryList) -Force
                }
                $jsonStr = $cfg | ConvertTo-Json -Depth 10
                [System.IO.File]::WriteAllText($SkillsJsonPath, $jsonStr + "`n", [System.Text.UTF8Encoding]::new($false))
                Write-Host "`n[已更新配置] $SkillsJsonPath (全挂载模式已登记 $HubPosix)" -ForegroundColor Green
            }
        } else {
            # 单入口模式：若存在旧的整仓 path 条目则安全移除，避免把课题目录重复扫入全局技能列表
            $kept = [System.Collections.Generic.List[object]]::new()
            $removedWholeHub = $false
            foreach ($e in $entryList) {
                if ($null -ne $e -and ($e.PSObject.Properties["path"]) -and (([string]$e.path).TrimEnd("/") -ieq $HubPosix)) {
                    $removedWholeHub = $true
                    continue
                }
                $kept.Add($e)
            }
            if ($removedWholeHub) {
                if ($null -ne $cfg.PSObject.Properties["entries"]) {
                    $cfg.entries = @($kept)
                } else {
                    $cfg | Add-Member -NotePropertyName entries -NotePropertyValue @($kept) -Force
                }
                $jsonStr = $cfg | ConvertTo-Json -Depth 10
                [System.IO.File]::WriteAllText($SkillsJsonPath, $jsonStr + "`n", [System.Text.UTF8Encoding]::new($false))
                Write-Host "`n[已精简配置] $SkillsJsonPath (已移除整仓扫描，仅常驻 skills/hub-sync 单入口)" -ForegroundColor Green
            }
        }
    }

    $GeminiMd = Join-Path $GeminiBase "GEMINI.md"
    if (-not (Test-Path -LiteralPath $GeminiMd)) {
        [System.IO.File]::WriteAllText($GeminiMd, "除非我另有要求，请始终使用简体中文回复。`n", [System.Text.UTF8Encoding]::new($false))
        Write-Host "[已创建默认全局规则] $GeminiMd" -ForegroundColor Green
    } else {
        Write-Host "[保留已有全局规则] $GeminiMd" -ForegroundColor DarkGray
    }

    # 安全合并 Antigravity hooks.json：为 hub-sync 注册极速预注入 + 工具路由 + 轮数自检存档提醒 PreInvocation 钩子
    if (Test-Path -LiteralPath $HookPy) {
        if ($pyCmd) {
            $HooksJsonPath = Join-Path $GeminiConfigDir "hooks.json"
            $hookObj = [ordered]@{}
            $hooksOk = $true
            if (Test-Path -LiteralPath $HooksJsonPath) {
                $rawHooks = Get-Content -LiteralPath $HooksJsonPath -Raw -Encoding UTF8
                if (-not [string]::IsNullOrWhiteSpace($rawHooks)) {
                    try {
                        $parsedHooks = $rawHooks | ConvertFrom-Json
                        foreach ($hp in $parsedHooks.PSObject.Properties) {
                            $hookObj[$hp.Name] = $hp.Value
                        }
                    } catch {
                        Write-Host "[警告] $HooksJsonPath JSON 格式异常，已跳过写入以免破坏原配置：$($_.Exception.Message)" -ForegroundColor Yellow
                        $hooksOk = $false
                    }
                }
            }
            if ($hooksOk) {
                # 使用相对 hooks.json 所在目录的 skills/hub-sync/hook.py（零空格零引号，避免 Windows cmd /c 引号转义问题）
                $hookObj["hub-sync-instant"] = [ordered]@{
                    PreInvocation = @(
                        [ordered]@{
                            type    = "command"
                            command = "$pyCmd -B -S skills/hub-sync/hook.py"
                            timeout = 5
                        }
                    )
                }
                $hooksOut = $hookObj | ConvertTo-Json -Depth 10
                [System.IO.File]::WriteAllText($HooksJsonPath, $hooksOut + "`n", [System.Text.UTF8Encoding]::new($false))
                Write-Host "[已启用极速钩子] $HooksJsonPath (hub-sync-instant: 极速接力 + 工具路由 + 轮数自检提醒)" -ForegroundColor Green
            }
        } else {
            Write-Host "[提示] 未检测到 Python，已跳过注册 Antigravity hub-sync 钩子（装好 Python 后重跑本脚本即可开启）" -ForegroundColor DarkGray
        }
    }
}

# 5. 若检测到 Claude Code (.claude)，安全合并 settings.json（UserPromptSubmit + PreCompact 钩子）
$ClaudeBase = Join-Path $env:USERPROFILE ".claude"
if ((Test-Path -LiteralPath $ClaudeBase) -and (Test-Path -LiteralPath $HookPy)) {
    if ($pyCmd) {
        $ClaudeSettings = Join-Path $ClaudeBase "settings.json"
        $claudeHookPyPosix = ($HookPy -replace "\\", "/")
        $claudeHookCmd = if ($claudeHookPyPosix -match "\s") {
            "$pyCmd -B -S `"$claudeHookPyPosix`""
        } else {
            "$pyCmd -B -S $claudeHookPyPosix"
        }

        $ccCfg = [ordered]@{}
        $ccOk = $true
        if (Test-Path -LiteralPath $ClaudeSettings) {
            $rawCc = Get-Content -LiteralPath $ClaudeSettings -Raw -Encoding UTF8
            if (-not [string]::IsNullOrWhiteSpace($rawCc)) {
                try {
                    $parsedCc = $rawCc | ConvertFrom-Json
                    foreach ($p in $parsedCc.PSObject.Properties) {
                        $ccCfg[$p.Name] = $p.Value
                    }
                } catch {
                    Write-Host "[警告] $ClaudeSettings JSON 格式异常，已跳过写入以免破坏原配置：$($_.Exception.Message)" -ForegroundColor Yellow
                    $ccOk = $false
                }
            }
        }
        if ($ccOk) {
            $hooksMap = [ordered]@{}
            if ($ccCfg.Contains("hooks") -and $null -ne $ccCfg["hooks"]) {
                foreach ($hp in $ccCfg["hooks"].PSObject.Properties) {
                    $hooksMap[$hp.Name] = $hp.Value
                }
            }

            foreach ($evSpec in @(
                @{ Event = "UserPromptSubmit"; Matcher = "" },
                @{ Event = "PreCompact";       Matcher = "auto|manual" }
            )) {
                $evName = $evSpec.Event
                $kept = [System.Collections.Generic.List[object]]::new()
                if ($hooksMap.Contains($evName) -and $null -ne $hooksMap[$evName]) {
                    foreach ($grp in @($hooksMap[$evName])) {
                        $isOldHub = $false
                        if ($null -ne $grp -and $grp.PSObject.Properties["hooks"] -and $null -ne $grp.hooks) {
                            foreach ($h in @($grp.hooks)) {
                                if ($null -ne $h -and $h.PSObject.Properties["command"] -and ([string]$h.command -match "hub-sync[/\\]hook\.py")) {
                                    $isOldHub = $true
                                    break
                                }
                            }
                        }
                        if (-not $isOldHub) {
                            $kept.Add($grp)
                        }
                    }
                }
                $kept.Add([ordered]@{
                    matcher = $evSpec.Matcher
                    hooks   = @(
                        [ordered]@{
                            type    = "command"
                            command = $claudeHookCmd
                            timeout = 5
                        }
                    )
                })
                $hooksMap[$evName] = @($kept)
            }

            $ccCfg["hooks"] = $hooksMap
            $ccOut = $ccCfg | ConvertTo-Json -Depth 12
            [System.IO.File]::WriteAllText($ClaudeSettings, $ccOut + "`n", [System.Text.UTF8Encoding]::new($false))
            Write-Host "[已启用 Claude Code 钩子] $ClaudeSettings (UserPromptSubmit + PreCompact)" -ForegroundColor Green
        }
    } else {
        Write-Host "[提示] 未检测到 Python，已跳过注册 Claude Code 钩子（装好 Python 后重跑本脚本即可开启）" -ForegroundColor DarkGray
    }
}

# 5.5 若检测到 Codex (.codex)，安全同步 ~/.codex/AGENTS.md 全局路由规则（围栏隔离，不覆盖其他规则）
$CodexBase = Join-Path $env:USERPROFILE ".codex"
if (Test-Path -LiteralPath $CodexBase) {
    $CodexAgents = Join-Path $CodexBase "AGENTS.md"
    $startTag = "<!-- agent-hub:start -->"
    $endTag = "<!-- agent-hub:end -->"
    $codexBlock = @'
<!-- agent-hub:start -->
# Agent Hub 接力（各工作区通用）

仅在用户发出 Agent Hub 口令时适用。识别口令先于课题初始化，提到口令的问题或普通任务不触发。

- 口令与参数可用半角或全角空格、制表符、中英文逗号或冒号分隔；中文工具口令（如「工具泛读」「用泛读」「工具测序」）与紧凑接力代号（如「接力1a」）也支持无空格连写（仅精确命中已注册别名或紧凑代号时触发）。英文口令忽略大小写，保留参数内部标点。仅识别用户请求，忽略引用、附件名及附件正文中的口令。
- 「存档 / sync / 保存进度 / 执行存档 / 存档吧」「检索 / hub-search / 查避坑」「校验仓 / hub check」「接力提问 / 续接提问 / 接力，提问」「归档提问 / 记进答疑本」按 `$HOME/.codex/skills/hub-sync/SKILL.md` 的相应流程处理。答疑与普通课题分开。优先复用本轮钩子结果，流程提示不代表已执行。
- 「用 <工具名或代号> [任务]」及中文连写（如「工具泛读」「用泛读」）沿用下方工具查询流程，仅在代号、工具 ID 或别名唯一精确匹配时启用。未精确匹配则按普通请求处理，不展示工具卡。
- 用户明确发出「工具」「工具箱」「tools」或带词/连写工具口令时，**必须先走 `hub-sync`，严禁跳过直接用内置能力在对话里总结附带 PDF/文件**。保留当前目录，同次读取 `$HOME/.codex/skills/hub-sync/SKILL.md` 并运行 `python -B -S -X utf8 "$HOME/.codex/skills/hub-sync/discover.py" --mode tools --format card`（macOS/Linux 用 `python3`；带词如「工具，泛读」或连写「工具泛读」将工具名或代号作为 `--query` 参数，保留后续任务）。唯一命中后读取真实仓库下对应工具的 `SKILL.md` 并按其标准交付产物（如泛读交付 HTML 至平级 `paper-notes/skim/`）。无词或未唯一命中时原样展示工具卡。
- 独立的「接力」「续接」「接入课题」「resume」及带代号/关键词/连写形式（如「接力1a」）都交给 `hub-sync`。保留当前工作目录，同次读取 `$HOME/.codex/skills/hub-sync/SKILL.md` 并运行 `python -B -S -X utf8 "$HOME/.codex/skills/hub-sync/discover.py" --format card`（带词传 `--query`）。专用口令「接力提问」按 QA 流程执行。
- 发现阶段不初始化项目、不列目录、不递归搜索、不探测设备或服务器。若入口缺失，只查已配置的 `AGENT_HUB_ROOT` 或 `~/.config/agent-hub/root` 指向的 `hub-sync`，失败就报告具体错误。
- 0 课题冷启动或后续新建课题时，先查 `_shared/README.md`，基于 `_template/` 建好档案的同时，默认必须在 `agent-hub` 平级真实创建对应的外置数据/工程目录 `../<workspace>/` 并填入 `PROGRESS.md` 的 `workspace:`。未唯一锁定时原样展示选择卡；用户回复代号按本对话最近一张对应卡映射定位；锁定后仅加载目标课题、目标支线和必要资料。
<!-- agent-hub:end -->
'@ -replace "`r`n", "`n"

    $newCodexText = $null
    if (-not (Test-Path -LiteralPath $CodexAgents)) {
        $newCodexText = $codexBlock.TrimEnd("`n") + "`n"
    } else {
        $rawCodex = ([System.IO.File]::ReadAllText($CodexAgents, [System.Text.UTF8Encoding]::new($false))) -replace "`r`n", "`n"
        $sIdx = $rawCodex.IndexOf($startTag)
        $eIdx = $rawCodex.IndexOf($endTag)
        if ($sIdx -ge 0 -and $eIdx -gt $sIdx) {
            $before = $rawCodex.Substring(0, $sIdx)
            $after = $rawCodex.Substring($eIdx + $endTag.Length)
            $newCodexText = ($before + $codexBlock.TrimEnd("`n") + $after).TrimEnd("`n") + "`n"
        } else {
            $trimmedCodex = $rawCodex.TrimStart()
            $h1Matches = [regex]::Matches($trimmedCodex, '(?m)^#\s+')
            if ($trimmedCodex.StartsWith("# Agent Hub 接力（各工作区通用）") -and $h1Matches.Count -le 1) {
                $newCodexText = $codexBlock.TrimEnd("`n") + "`n"
            } elseif ($rawCodex -notmatch "#\s*Agent Hub\s*接力") {
                if ([string]::IsNullOrWhiteSpace($rawCodex)) {
                    $newCodexText = $codexBlock.TrimEnd("`n") + "`n"
                } else {
                    $newCodexText = $rawCodex.TrimEnd() + "`n`n" + $codexBlock.TrimEnd("`n") + "`n"
                }
            } else {
                Write-Host "[提示] $CodexAgents 已含自定义规则与旧版无围栏 Agent Hub 片段，已跳过自动修改以免覆盖。" -ForegroundColor Yellow
            }
        }
    }

    if ($null -ne $newCodexText) {
        [System.IO.File]::WriteAllText($CodexAgents, $newCodexText, [System.Text.UTF8Encoding]::new($false))
        Write-Host "[已同步 Codex 全局规则] $CodexAgents" -ForegroundColor Green
    }
}

# 6. 检查 Windows 应用商店假 python 别名占坑，提前提醒（适用于 Codex / Claude Code / Antigravity 全客户端）
$defaultPy = Get-Command python -ErrorAction SilentlyContinue
if ($defaultPy -and ($defaultPy.Source -match "WindowsApps\\python")) {
    Write-Host "`n[注意] 检测到系统默认 python 指向 Windows 应用商店占位别名 ($($defaultPy.Source))" -ForegroundColor Yellow
    Write-Host "  这会导致 Codex 等客户端运行接力/Python 技能时首次静默失败（退出码 1）。" -ForegroundColor Yellow
    Write-Host "  -> 建议关闭别名：Windows 开始菜单搜「管理应用执行别名」，关掉 python.exe 与 python3.exe；" -ForegroundColor DarkYellow
    Write-Host "  -> 如尚未安装全局 Python，可运行：winget install --id Python.Python.3.12 -e --source winget" -ForegroundColor DarkYellow
}

$modeLabel = if ($IncludeAll) { "全挂载模式（$($SkillDirs.Count) 个目录）" } else { "单入口精简模式（仅常驻 hub-sync，所有 _tools/ 工具与课题按需加载）" }
Write-Host "`n全部完成！当前为 $modeLabel。" -ForegroundColor Cyan
Write-Host "下一步：打开 AI 客户端，输入「接力」接入或创建课题，输入「工具」按需打开科研工具箱！" -ForegroundColor Gray
