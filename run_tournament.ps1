# run_tournament.ps1 - the strategy tournament's trading-day step (tournament.py day).
#
# Scheduled by setup_schedule.ps1 as PaperTraderTournament at 21:40 and 22:40 Kyiv on weekdays
# (two triggers because the US close is 22:00 or 23:00 Kyiv depending on the clock changes).
# tournament.py itself acts only 12-25 minutes before the close, once a day: it records every
# strategy's virtual buys and sells at near-close prices and sends the live strategies'
# market-on-close paper orders. A failure is sent to Telegram.

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $dir
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
New-Item -ItemType Directory -Force "$dir\logs" | Out-Null
$log = "$dir\logs\tournament-$(Get-Date -Format yyyy-MM-dd).log"

$out = @(python "$dir\tournament.py" day 2>&1 | ForEach-Object { "$_" })
$code = $LASTEXITCODE
if (($out -join "`n") -match "Nothing to do|Already ran today") { exit 0 }
@("===== $(Get-Date) tournament.py day (exit $code) =====") + $out | Out-File -Append -Encoding utf8 $log
if ($code -ne 0 -or ($out -join "`n") -match "Traceback|failed") {
    $tail = ($out | Select-Object -Last 6) -join "`n"
    $tmp = Join-Path ([System.IO.Path]::GetTempPath()) "tradebot-tournament-msg.txt"
    [System.IO.File]::WriteAllText($tmp, "Tradebot strategy tournament: today's run had a problem.`n$tail`nLog: $log",
        (New-Object System.Text.UTF8Encoding $false))
    python -c "import sys; from daily_report import telegram_send; telegram_send(open(sys.argv[1], encoding='utf-8').read())" $tmp 2>&1 |
        Out-File -Append -Encoding utf8 $log
    Remove-Item $tmp -Force -ErrorAction SilentlyContinue
}
