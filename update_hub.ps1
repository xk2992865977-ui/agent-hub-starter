# Agent Hub 一键无冲突同步上游框架脚本（Windows）
# 说明：
#   1. 从上游 GitHub 仓库增量更新公共框架与通用技能（含上游未来新增的通用技能）；
#   2. 严格保护本机个人数据：绝不碰任何个人课题目录、绝不覆盖 _shared/、绝不复活已自动清理的 check_env.*；
#   3. 同步完成后自动重跑 link_skills.ps1，确保新增技能与钩子即时在所有 AI 客户端生效。
# 用法：
#   powershell -ExecutionPolicy Bypass -File .\update_hub.ps1
#   powershell -ExecutionPolicy Bypass -File .\update_hub.ps1 -DryRun   # 仅预览变更，不写入磁盘
param(
    [string]$RepoUrl = "https://github.com/xk2992865977-ui/agent-hub-starter",
    [string]$Branch = "main",
    [string]$LocalSource = "",
    [switch]$DryRun,
    [switch]$Rollback,
    [switch]$NoLink
)

$ErrorActionPreference = "Stop"

$HubRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not (Test-Path -LiteralPath (Join-Path $HubRoot "AGENTS.md"))) {
    Write-Host "[错误] 未在 $HubRoot 找到 AGENTS.md，请在 agent-hub 根目录内运行本脚本。" -ForegroundColor Red
    exit 1
}

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Agent Hub 上游框架一键同步（保护个人课题与 _shared/）" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
if ($DryRun) {
    Write-Host "  [预演模式 -DryRun] 仅对比差异，不修改任何本地文件。" -ForegroundColor Magenta
}

$tmpRoot = $null
$srcRoot = $null

$python = Get-Command python -ErrorAction SilentlyContinue
$pyArgs = @()
if (-not $python -or $python.Source -like "*\WindowsApps\*") {
    $python = Get-Command py
    $pyArgs += "-3"
}
$pyArgs += @("-B", "-X", "utf8", (Join-Path $HubRoot "hub-sync\upgrade.py"), "--root", $HubRoot)
if ($DryRun) { $pyArgs += "--dry-run" }

try {
    if ($Rollback) {
        $pyArgs += "--rollback"
    } else {
    # 1. 获取上游源码目录（支持本地目录测试 / git 浅克隆 / HTTPS ZIP 降级下载）
    if (-not [string]::IsNullOrWhiteSpace($LocalSource)) {
        $srcRoot = (Resolve-Path -LiteralPath $LocalSource).Path
        Write-Host ">>> 使用本地上游目录：$srcRoot" -ForegroundColor Cyan
    } else {
        $tmpRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("agent-hub-update-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
        New-Item -ItemType Directory -Force -Path $tmpRoot | Out-Null

        $gitCmd = Get-Command git -ErrorAction SilentlyContinue
        $repoClean = $RepoUrl.TrimEnd("/")
        if ($repoClean.EndsWith(".git")) { $repoClean = $repoClean.Substring(0, $repoClean.Length - 4) }

        if ($gitCmd) {
            $cloneDir = Join-Path $tmpRoot "repo"
            Write-Host ">>> 正在通过 Git 拉取最新上游 ($repoClean @ $Branch)..." -ForegroundColor Cyan
            $gitArgs = @("clone", "--depth", "1", "--branch", $Branch, "$repoClean.git", $cloneDir)
            & $gitCmd.Source @gitArgs
            if ($LASTEXITCODE -ne 0) {
                throw "Git 拉取失败（退出码 $LASTEXITCODE）。如网络受限请配置代理或检查仓库访问权限。"
            }
            $srcRoot = $cloneDir
        } else {
            $zipUrl = "$repoClean/archive/refs/heads/$Branch.zip"
            $zipFile = Join-Path $tmpRoot "upstream.zip"
            $extractDir = Join-Path $tmpRoot "extracted"
            Write-Host ">>> 本机未安装 Git，改用 HTTPS 下载最新压缩包 ($zipUrl)..." -ForegroundColor Cyan
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -Uri $zipUrl -OutFile $zipFile -UseBasicParsing
            Expand-Archive -Path $zipFile -DestinationPath $extractDir -Force
            $subDirs = @(Get-ChildItem -LiteralPath $extractDir -Directory)
            if ($subDirs.Count -eq 1) {
                $srcRoot = $subDirs[0].FullName
            } else {
                $srcRoot = $extractDir
            }
        }
    }

        $pyArgs += @("--source", $srcRoot)
    }
    & $python.Source @pyArgs
    if ($LASTEXITCODE -ne 0) { throw "升级或回滚未完成，请查看上面的事务日志。" }
    if ($DryRun) { exit 0 }

    # 4. 自动重跑 link_skills.ps1，确保上游新增的通用技能与最新钩子即时挂载到所有 AI 客户端
    $linkScript = Join-Path $HubRoot "link_skills.ps1"
    if (-not $NoLink -and (Test-Path -LiteralPath $linkScript)) {
        Write-Host "`n>>> 正在刷新 AI 客户端技能挂载与极速钩子..." -ForegroundColor Cyan
        & powershell -NoProfile -ExecutionPolicy Bypass -File $linkScript
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[提示] link_skills.ps1 返回非零退出码 ($LASTEXITCODE)，请按需手动重跑 .\link_skills.ps1。" -ForegroundColor Yellow
        }
    }

    # 检测历史旧版平铺公共工具目录或已更名的旧核心工具，友好提示已迁入 _tools/core/（绝不擅自删除）
    $legacyTools = @()
    foreach ($pair in @(
        @("paper-reading", "_tools\core\paper-reading"),
        @("group-meeting-ppt", "_tools\core\group-meeting-ppt"),
        @("plasmid-cloning", "_tools\core\plasmid-cloning"),
        @("sangon-kbseq", "_tools\core\sequencing-order"),
        @("_tools\core\sangon-kbseq", "_tools\core\sequencing-order")
    )) {
        $oldDir = Join-Path $HubRoot $pair[0]
        $newDir = Join-Path $HubRoot $pair[1]
        if ((Test-Path -LiteralPath $oldDir) -and (Test-Path -LiteralPath $newDir) -and (-not (Test-Path -LiteralPath (Join-Path $oldDir "PROGRESS.md")))) {
            $legacyTools += "$($pair[0]) -> $($pair[1])"
        }
    }
    if ($legacyTools.Count -gt 0) {
        Write-Host "`n[迁移提示] 以下旧版工具目录已升级/更名至新路径（全局仅常驻 hub-sync 单入口）：" -ForegroundColor Yellow
        foreach ($item in $legacyTools) {
            Write-Host "  - $item" -ForegroundColor Yellow
        }
        Write-Host "  确认旧目录内无你的私改文件后，可手动删除这些旧目录（避免与新版重复展示）。" -ForegroundColor DarkYellow
    }

    Write-Host "`n✅ 框架事务已处理。你的个人课题、_shared/ 与 _tools/pro|custom 均已完整保留。" -ForegroundColor Green
}
finally {
    if ($tmpRoot -and (Test-Path -LiteralPath $tmpRoot)) {
        Remove-Item -LiteralPath $tmpRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
