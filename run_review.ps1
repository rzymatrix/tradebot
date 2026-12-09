# run_review.ps1 - started by Windows Task Scheduler on weekdays at 23:25 Kyiv (after the report).
# Claude studies every trade of the day (trade_postmortem.py), finds the mistakes and what worked,
# and learns from them: trade journal, LESSONS.md, learned-* analysis skills (which the hourly
# market analysis follows), review-<date>.md, and a "what I learned today" message sent to Telegram.
# It cannot trade or change the bots' code; rule changes are proposals for you.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
# Use the installed Python, not the Microsoft Store "python" alias: an App Installer update on
# 09 Dec put that alias first in PATH and every run failed with "Python was not found".
$pyBin = Join-Path $env:LOCALAPPDATA "Python\bin"
if (Test-Path "$pyBin\python.exe") { $env:PATH = "$pyBin;$env:PATH" }
Set-Location $dir
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8     # read UTF-8 output (emoji, Cyrillic) correctly
New-Item -ItemType Directory -Force "$dir\logs", "$dir\lessons" | Out-Null
$log = "$dir\logs\review-$(Get-Date -Format yyyy-MM-dd).log"
$today = Get-Date -Format yyyy-MM-dd

"===== $(Get-Date) =====" | Out-File -Append -Encoding utf8 $log
if (-not (Test-Path "$dir\logs\intraday-$today.log")) {
    "No trading log for $today (market closed or the bots didn't run) - nothing to review." | Out-File -Append -Encoding utf8 $log
    exit 0
}

# Learn from the whole market too: today's movers, market conditions, setup scorecard (Yahoo),
# and insider purchases from SEC filings. Read-only; results go to lessons\market\.
"--- market study ---" | Out-File -Append -Encoding utf8 $log
python "$dir\market_study.py" 2>&1 | Select-Object -Last 3 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
"--- insider buying (SEC Form 4) ---" | Out-File -Append -Encoding utf8 $log
python "$dir\insider_buys.py" --days 4 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log

claude -p "Use the daily-review skill to review today's trading day, $today, and learn from it. Write only the files the skill lists (all in lessons\, including your learned skills in lessons\skills)." `
    --allowedTools "Read,Glob,Grep,Skill,Bash(python trade_postmortem.py:*),Bash(python skill_scorecard.py),Edit(lessons/**)" `
    2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log

$summary = "$dir\lessons\telegram-$today.txt"
if (Test-Path $summary) {
    python -c "import sys; from daily_report import telegram_send; telegram_send(open(sys.argv[1], encoding='utf-8').read())" $summary 2>&1 |
        ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
    if ($LASTEXITCODE -eq 0) { "Summary sent to Telegram." | Out-File -Append -Encoding utf8 $log }
} else {
    "The review wrote no summary." | Out-File -Append -Encoding utf8 $log
    python -c "from daily_report import telegram_send; telegram_send('Tradebot daily review failed tonight: no summary was written. See logs\\review-$today.log.')" 2>&1 |
        ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
}
