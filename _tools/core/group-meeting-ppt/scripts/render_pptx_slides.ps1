<#
.SYNOPSIS
    使用本机 Microsoft PowerPoint COM 静默导出 .pptx 每一页为高清 PNG，供逐页视觉质检。
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File render_pptx_slides.ps1 -PptxPath "demo.pptx" -OutDir "C:\Temp\slides_qa" -Width 1600
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$PptxPath,

    [Parameter(Mandatory = $true)]
    [string]$OutDir,

    [int]$Width = 1600
)

$ErrorActionPreference = "Stop"

$FullPptx = (Resolve-Path -LiteralPath $PptxPath).Path
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$FullOut = (Resolve-Path -LiteralPath $OutDir).Path

# 清理旧导出的 Slide*.PNG 避免残留
Get-ChildItem -Path $FullOut -Filter "Slide*.PNG" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue

$ppt = $null
$pres = $null
try {
    $ppt = New-Object -ComObject PowerPoint.Application
    # 静默打开只读窗口（WithWindow = 0 / msoFalse）
    $pres = $ppt.Presentations.Open($FullPptx, -1, 0, 0)
    $sw = [double]$pres.PageSetup.SlideWidth
    $sh = [double]$pres.PageSetup.SlideHeight
    $ratio = if ($sw -gt 0 -and $sh -gt 0) { $sh / $sw } else { 9.0 / 16.0 }
    $height = [int]([Math]::Round($Width * $ratio))
    $idx = 1
    foreach ($slide in $pres.Slides) {
        $fname = ("Slide{0:D2}.png" -f $idx)
        $target = Join-Path $FullOut $fname
        $slide.Export($target, "PNG", $Width, $height)
        Write-Host "[EXPORT] $target"
        $idx++
    }
    Write-Host "[OK] Exported $($idx - 1) slides to $FullOut"
}
finally {
    if ($pres -ne $null) {
        try { $pres.Close() } catch {}
        [System.Runtime.InteropServices.Marshal]::ReleaseComObject($pres) | Out-Null
    }
    if ($ppt -ne $null) {
        try {
            if ($ppt.Presentations.Count -eq 0) { $ppt.Quit() }
        } catch {}
        [System.Runtime.InteropServices.Marshal]::ReleaseComObject($ppt) | Out-Null
    }
    [GC]::Collect()
    [GC]::WaitForPendingFinalizers()
}
