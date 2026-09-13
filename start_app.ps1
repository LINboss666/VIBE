# LCSC Sample Coupon Helper - launcher (single-service mode)
# If the backend is not running, start it fully detached via WMI
# (closing this window or TRAE will NOT stop the backend), then open the browser.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Test-Port([int]$Port) {
    try {
        $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop
        return $conn.Count -gt 0
    } catch {
        return $false
    }
}

if (-not (Test-Port 8000)) {
    Write-Host "Backend is not running, starting in background..."
    $py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    $result = ([wmiclass]'Win32_Process').Create('"' + $py + '" -m backend.main', $PSScriptRoot)
    if ($result.ReturnValue -ne 0) {
        Write-Host ("Failed to start backend, WMI return code: " + $result.ReturnValue)
    } else {
        Write-Host ("Backend started (PID " + $result.ProcessId + ")")
    }
    # Wait for the service to be ready (up to 60s; first launch crawls brand data)
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 1
        try {
            $null = Invoke-WebRequest -Uri "http://127.0.0.1:8000/api/health" -UseBasicParsing -TimeoutSec 2
            $ready = $true
            break
        } catch { }
    }
    if (-not $ready) {
        Write-Host "Backend startup timeout; the page may still be loading data, refresh later."
    }
} else {
    Write-Host "Backend is already running."
}

Start-Process "http://127.0.0.1:8000"
