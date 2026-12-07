# run_review.ps1 - started by Windows Task Scheduler on weekdays at 23:25 Kyiv (after the report).
# Claude reviews the whole trading day with the daily-review skill: trades, P&L, errors, alerts,
# automatic fixes and the market analysis. It writes lessons\review-<date>.md, rewrites
# lessons\LESSONS.md (which the hourly market analysis and later Claude sessions read), and a short
# summary that is sent to Telegram. Read-only for trading: it can only write files in lessons\.

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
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

claude -p "Use the daily-review skill to review today's trading day, $today. Write only the files in lessons\ that the skill lists." `
    --allowedTools "Read,Glob,Grep,Skill,Write(lessons/**),Edit(lessons/**)" `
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
