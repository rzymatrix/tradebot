# run_report.ps1 - started by Windows Task Scheduler on weekdays at 23:10 Kyiv (after the US close).
# Sends the read-only end-of-day account report to Telegram (daily_report.py --telegram).
# Needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID saved with setx, and IB Gateway logged in.

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $dir
New-Item -ItemType Directory -Force "$dir\logs" | Out-Null
$log = "$dir\logs\report-$(Get-Date -Format yyyy-MM-dd).log"

"===== $(Get-Date) =====" | Out-File -Append -Encoding utf8 $log
python "$dir\daily_report.py" --telegram 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
