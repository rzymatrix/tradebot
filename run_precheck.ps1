# run_precheck.ps1 - started by Windows Task Scheduler on weekdays at 15:20 and 16:20 Kyiv.
# health_check.py only acts when the US open is 5-15 minutes away, then sends a Telegram
# message: "everything is working" or a list of what is wrong. Read-only, places no orders.

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
# Use the installed Python, not the Microsoft Store "python" alias: an App Installer update on
# 09 Dec put that alias first in PATH and every run failed with "Python was not found".
$pyBin = Join-Path $env:LOCALAPPDATA "Python\bin"
if (Test-Path "$pyBin\python.exe") { $env:PATH = "$pyBin;$env:PATH" }
Set-Location $dir
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8     # read UTF-8 output (emoji, Cyrillic) correctly
New-Item -ItemType Directory -Force "$dir\logs" | Out-Null
$log = "$dir\logs\precheck-$(Get-Date -Format yyyy-MM-dd).log"

"===== $(Get-Date) =====" | Out-File -Append -Encoding utf8 $log
python "$dir\health_check.py" 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
