# run_intraday.ps1 - started by Windows Task Scheduler every 5 minutes on weekdays.
#   1. trader_ibkr.py        swing trades from Claude's latest watchlist.json (rewritten hourly) (entries, breakeven stops)
#   2. intraday_momentum.py  intraday momentum buys/sells on 5-minute bars, flat before the close
# Paper account only. When the market is closed both exit quietly and nothing is written.

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $dir
New-Item -ItemType Directory -Force "$dir\logs" | Out-Null
$log = "$dir\logs\intraday-$(Get-Date -Format yyyy-MM-dd).log"

foreach ($script in "trader_ibkr.py", "intraday_momentum.py") {
    $out = python "$dir\$script" 2>&1 | ForEach-Object { "$_" }
    if (($out -join "`n") -match "Market closed\. Nothing to do\.") { continue }
    "===== $(Get-Date) $script =====" | Out-File -Append -Encoding utf8 $log
    $out | Out-File -Append -Encoding utf8 $log
}
