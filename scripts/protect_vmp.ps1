# 使用 VMProtect 控制台版（VMProtect_Con.exe）对打包产物加壳
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts/protect_vmp.ps1
#   powershell -ExecutionPolicy Bypass -File scripts/protect_vmp.ps1 -VMProtectConPath "D:\VMProtect\VMProtect_Con.exe"
# 说明：
#   - 需已安装 VMProtect（Ultimate / Professional；Lite 版不含控制台）。
#   - 默认用“无工程文件”方式直接保护（等价于 VMProtect_Con 输入.exe 输出.exe）。
#     如已在 GUI 中建好 .vmp 工程，可用 -ProjectFile 传入（内部走 -pf）。
param(
    [string]$VMProtectConPath = "",        # VMProtect_Con.exe 完整路径；留空自动探测
    [string]$InputExe = "",                # 待保护的 exe；留空用默认打包产物
    [string]$ProjectFile = ""              # 可选：GUI 生成的 .vmp 工程文件
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not $InputExe) { $InputExe = "release\LCSC-Coupon-Helper\LCSC-Coupon-Helper.exe" }
if (-not (Test-Path $InputExe)) { throw "未找到待保护文件: $InputExe（请先运行打包脚本生成 exe）" }
$absInput = (Resolve-Path $InputExe).Path

# 1) 定位 VMProtect_Con.exe
if (-not $VMProtectConPath) {
    $candidates = @(
        "C:\Program Files\VMProtect\VMProtect_Con.exe",
        "C:\Program Files (x86)\VMProtect\VMProtect_Con.exe",
        "D:\VMProtect\VMProtect_Con.exe",
        (Join-Path $root "tools\VMProtect\VMProtect_Con.exe")
    )
    foreach ($c in $candidates) {
        if (Test-Path $c) { $VMProtectConPath = $c; break }
    }
}
if (-not $VMProtectConPath -or -not (Test-Path $VMProtectConPath)) {
    throw "未找到 VMProtect_Con.exe。请安装 VMProtect（非 Lite 版）后，用 -VMProtectConPath 指定其完整路径。"
}
Write-Host "[VMP] 使用: $VMProtectConPath"

# 2) 输出路径：同目录下 .vmp 后缀的临时保护文件
$outDir = Split-Path -Parent $absInput
$baseName = [IO.Path]::GetFileNameWithoutExtension($absInput)
$absOutput = Join-Path $outDir ($baseName + ".vmp.tmp.exe")

# 3) 执行保护
Write-Host "[VMP] 保护中: $absInput -> $absOutput"
if ($ProjectFile) {
    & $VMProtectConPath $absInput $absOutput -pf $ProjectFile
} else {
    & $VMProtectConPath $absInput $absOutput
}
if ($LASTEXITCODE -ne 0) { throw "VMProtect 保护失败 (exit=$LASTEXITCODE)" }
if (-not (Test-Path $absOutput)) { throw "VMProtect 未生成输出文件: $absOutput" }

# 4) 用保护版替换原 exe（原始未保护版备份为 .orig.exe，便于回滚/对比）
$absBackup = Join-Path $outDir ($baseName + ".orig.exe")
Copy-Item $absInput $absBackup -Force
Move-Item $absOutput $absInput -Force
Write-Host "[VMP] 完成：已用 VMProtect 保护版替换 $absInput"
Write-Host "[VMP] 原始未保护版备份: $absBackup"
