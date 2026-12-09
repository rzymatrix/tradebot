# run_tournament.ps1 - the steps 18-35 minutes before the US close.
#
# Scheduled by setup_schedule.ps1 as PaperTraderTournament every 10 minutes from 19:20 to 22:50 Kyiv
# on weekdays (half days close at 20:00 Kyiv; the clock-change weeks move the close by an hour).
# NYSE stops taking market-on-close orders 10 minutes before the close; a rejected order is alerted.
# Both scripts act only 18-35 minutes before the close (tournament.WINDOW), once a day:
#   tournament.py day  every strategy's virtual buys and sells at near-close prices, and the real
#                      market-on-close orders (the risky book's dip-in-a-leader trades, and any
#                      strategy that earned real orders in the Lab book)
#   parking.py         idle cash into or out of the index fund (RSP), by SPY vs its 200-day average
# A failure is sent to Telegram.

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
# Use the installed Python, not the Microsoft Store "python" alias: an App Installer update on
# 09 Dec put that alias first in PATH and every run failed with "Python was not found".
$pyBin = Join-Path $env:LOCALAPPDATA "Python\bin"
if (Test-Path "$pyBin\python.exe") { $env:PATH = "$pyBin;$env:PATH" }
Set-Location $dir
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
New-Item -ItemType Directory -Force "$dir\logs" | Out-Null
$log = "$dir\logs\tournament-$(Get-Date -Format yyyy-MM-dd).log"

foreach ($step in @(@("tournament.py", "day"), @("parking.py"))) {
    $script = $step[0]
    $rest = @($step | Select-Object -Skip 1)
    $out = @(python "$dir\$script" @rest 2>&1 | ForEach-Object { "$_" })
    $code = $LASTEXITCODE
    if (($out -join "`n") -match "Nothing to do|Already ran today") { continue }
    @("===== $(Get-Date) $($step -join ' ') (exit $code) =====") + $out | Out-File -Append -Encoding utf8 $log
    if ($code -ne 0 -or ($out -join "`n") -match "Traceback|failed") {
        $tail = ($out | Select-Object -Last 6) -join "`n"
        $tmp = Join-Path ([System.IO.Path]::GetTempPath()) "tradebot-tournament-msg.txt"
        [System.IO.File]::WriteAllText($tmp, "Tradebot $($script): today's run near the close had a problem.`n$tail`nLog: $log",
            (New-Object System.Text.UTF8Encoding $false))
        python -c "import sys; from daily_report import telegram_send; telegram_send(open(sys.argv[1], encoding='utf-8').read())" $tmp 2>&1 |
            Out-File -Append -Encoding utf8 $log
        Remove-Item $tmp -Force -ErrorAction SilentlyContinue
    }
}
