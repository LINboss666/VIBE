# 构建并组装发布目录：PyInstaller exe + 浏览器内核 + 预置数据 + 启动脚本 + 说明
# 用法：powershell -ExecutionPolicy Bypass -File scripts/build_release.ps1
# 可选加壳：加 -WithVMP 后，若本机装有 VMProtect，则对 exe 额外执行 VMProtect 保护
#   powershell -ExecutionPolicy Bypass -File scripts/build_release.ps1 -WithVMP -VMProtectConPath "D:\VMProtect\VMProtect_Con.exe"
param(
    [switch]$WithVMP,
    [string]$VMProtectConPath = ""
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$rel = "release\LCSC-Coupon-Helper"
$pw = "$env:LOCALAPPDATA\ms-playwright"

Write-Host "[1/4] PyInstaller 构建 exe ..."
& ".venv\Scripts\pyinstaller.exe" --noconfirm --clean --distpath release --workpath build/backend LCSC-Helper.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 构建失败" }

Write-Host "[2/4] 复制 Playwright 浏览器内核（完整 Chromium + 无头壳 + ffmpeg）..."
New-Item -ItemType Directory -Force -Path "$rel\browsers", "$rel\data" | Out-Null
Copy-Item "$pw\chromium-1148" "$rel\browsers\" -Recurse -Force
Copy-Item "$pw\chromium_headless_shell-1148" "$rel\browsers\" -Recurse -Force
Copy-Item "$pw\ffmpeg-1010" "$rel\browsers\" -Recurse -Force
Copy-Item "$pw\.links" "$rel\browsers\" -Force

Write-Host "[3/4] 复制预置数据缓存（不含用户 Cookie）..."
Copy-Item "backend\data\pick_cache.json", "backend\data\brand_analysis.json", `
    "backend\data\brand_types.json", "backend\data\pick_config.json" "$rel\data\" -Force

Write-Host "[4/4] Copy launcher & readme ..."
# 用通配符避免脚本文件中文编码在不同 PowerShell 版本下的解析差异
Copy-Item "release_tpl\*" "$rel\" -Force

Write-Host "[5/5] Clean runtime leftovers (logs / debug.log) ..."
Remove-Item "$rel\logs" -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item "$rel\debug.log" -Force -ErrorAction SilentlyContinue

if ($WithVMP) {
    Write-Host "[6/6] VMProtect 加壳 ..."
    $protectArgs = @("-ExecutionPolicy", "Bypass", "-File", (Join-Path $PSScriptRoot "protect_vmp.ps1"))
    if ($VMProtectConPath) { $protectArgs += @("-VMProtectConPath", $VMProtectConPath) }
    & powershell @protectArgs
    if ($LASTEXITCODE -ne 0) { throw "VMProtect 加壳失败" }
}

Write-Host "Done: $rel"
