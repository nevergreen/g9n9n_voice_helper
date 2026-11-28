$ErrorActionPreference = "SilentlyContinue"
$proj = Split-Path -Parent $MyInvocation.MyCommand.Path
$pyw = Join-Path $proj ".venv\Scripts\pythonw.exe"
$pip = Join-Path $proj ".venv\Scripts\pip.exe"
$req = Join-Path $proj "requirements.txt"
$app = Join-Path $proj "app.py"

# 首次克隆运行时自动创建虚拟环境并安装依赖
if (-not (Test-Path $pyw)) {
    Write-Host "首次运行：正在初始化 Python 虚拟环境并安装依赖，请稍候..." -ForegroundColor Cyan
    python -m venv (Join-Path $proj ".venv")
    & $pip install -r $req
}

# 检查管理员权限，未提权则自动请求 UAC 提权以启用 BthPort ETW 遥控器全按键监听
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Start-Process -FilePath "powershell.exe" -Verb RunAs -WindowStyle Hidden -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    exit
}

# 平滑关闭同目录旧实例，避免蓝牙通道冲突
$escapedApp = [regex]::Escape($app)
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match $escapedApp } | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 350

# 启动任务栏常驻语音输入栏
Start-Process -FilePath $pyw -ArgumentList "`"$app`"" -WorkingDirectory $proj
