# run_intraday.ps1 - started by Windows Task Scheduler every 5 minutes on weekdays.
# Two bots share the paper account, each with its own $100,000 book (bots.py):
#   main   careful rules,  watchlist.json
#   risky  looser rules,   watchlist_risky.json
# For each bot:
#   1. trader_ibkr.py        swing trades from Claude's latest watchlist (rewritten hourly)
#   2. intraday_momentum.py  intraday momentum buys/sells on 5-minute bars, flat before the close
# The scripts run one after another (never at the same time), and which bot goes first alternates
# every run, so neither always gets first pick of a stock both want.
# Paper account only. When the market is closed every script exits quietly and nothing is written.

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $dir
New-Item -ItemType Directory -Force "$dir\logs" | Out-Null
$log = "$dir\logs\intraday-$(Get-Date -Format yyyy-MM-dd).log"

$bots = "main", "risky"
if ([math]::Floor((Get-Date).Minute / 5) % 2 -eq 1) { $bots = "risky", "main" }

foreach ($bot in $bots) {
    foreach ($script in "trader_ibkr.py", "intraday_momentum.py") {
        $out = python "$dir\$script" --bot $bot 2>&1 | ForEach-Object { "$_" }
        if (($out -join "`n") -match "Market closed\. Nothing to do\.") { continue }
        "===== $(Get-Date) $script --bot $bot =====" | Out-File -Append -Encoding utf8 $log
        $out | Out-File -Append -Encoding utf8 $log
    }
}
