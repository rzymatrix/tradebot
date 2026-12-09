# run_report.ps1 - started by Windows Task Scheduler on weekdays at 23:10 Kyiv (after the US close).
# Sends the read-only end-of-day account report to Telegram (daily_report.py --telegram).
# Needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID saved with setx, and IB Gateway logged in.

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
# Use the installed Python, not the Microsoft Store "python" alias: an App Installer update on
# 09 Dec put that alias first in PATH and every run failed with "Python was not found".
$pyBin = Join-Path $env:LOCALAPPDATA "Python\bin"
if (Test-Path "$pyBin\python.exe") { $env:PATH = "$pyBin;$env:PATH" }
Set-Location $dir
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8     # read UTF-8 output (emoji, Cyrillic) correctly
New-Item -ItemType Directory -Force "$dir\logs" | Out-Null
$log = "$dir\logs\report-$(Get-Date -Format yyyy-MM-dd).log"

"===== $(Get-Date) =====" | Out-File -Append -Encoding utf8 $log
python "$dir\daily_report.py" --telegram 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log

# the day's intraday result at the prices the bot saw (ends the half-size probation, bots.py)
python "$dir\signal_pnl.py" --record 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log

# Automatic upkeep, once a day after the report:
# - repair the scheduled tasks if one was deleted or disabled (Telegram only if it fixed something)
python "$dir\health_check.py" --tasks-only 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
# - delete logs and analysis reports older than 30 days so the disk doesn't fill up
Get-ChildItem "$dir\logs", "$dir\reports" -File -Recurse -ErrorAction SilentlyContinue |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } |
    Remove-Item -Force -ErrorAction SilentlyContinue
