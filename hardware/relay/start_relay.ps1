# 微农云智视频中继一键启动（Windows PowerShell 5）
# 只启动尚未运行的实例；不停止模拟器/frpc，不修改数据库。
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = "D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe"
$relay = Join-Path $root "camera_relay.py"

function Start-RelayIfMissing([string]$configName, [string]$matchName) {
    $config = Join-Path $root $configName
    if (-not (Test-Path -LiteralPath $config)) {
        Write-Host "[SKIP] 缺少私有配置 $configName" -ForegroundColor Yellow
        return
    }
    $running = Get-CimInstance Win32_Process | Where-Object {
        $_.Name -eq "python.exe" -and $_.CommandLine -like "*camera_relay.py*$matchName*"
    }
    if ($running) {
        Write-Host "[OK] $configName 已在运行 (PID $($running.ProcessId -join ','))" -ForegroundColor Green
        return
    }
    Start-Process -FilePath $python -ArgumentList @("-u", "`"$relay`"", "--config", "`"$config`"") `
        -WorkingDirectory $root -WindowStyle Minimized
    Write-Host "[START] $configName" -ForegroundColor Cyan
}

Start-RelayIfMissing "webcam.local.json" "webcam.local.json"
Start-RelayIfMissing "cameras.local.json" "cameras.local.json"
Write-Host "视频中继启动命令已执行。日志窗口最小化；停止可在任务管理器结束对应 python.exe。"
