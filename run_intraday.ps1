# run_intraday.ps1 - started by Windows Task Scheduler every 5 minutes on weekdays.
# Two bots share the paper account, each with its own $100,000 book (bots.py):
#   main   careful rules,  watchlist.json
#   risky  looser rules,   watchlist_risky.json
# For each bot:
#   1. trader_ibkr.py        swing trades from Claude's latest watchlist (rewritten hourly)
#   2. intraday_momentum.py  intraday momentum buys/sells on 5-minute bars, flat before the close
# The scripts run one after another (never at the same time), and which bot goes first alternates
# every run, so neither always gets first pick of a stock both want.
# Each script gets at most $limitSec seconds. A script that hangs (e.g. after IBKR's connection
# drops) is stopped, so it can't keep its client id busy and block every later run.
# Paper account only. When the market is closed every script exits quietly and nothing is written.

param([int]$limitSec = 50)    # 4 scripts x 50 s stays inside the task's 4-minute limit

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $dir
New-Item -ItemType Directory -Force "$dir\logs" | Out-Null
$log = "$dir\logs\intraday-$(Get-Date -Format yyyy-MM-dd).log"
$env:PYTHONIOENCODING = "utf-8"

function Invoke-Limited($script, $bot) {
    $tmp = [System.IO.Path]::GetTempPath()
    $outFile = Join-Path $tmp "tradebot-$bot-$script.out"
    $errFile = Join-Path $tmp "tradebot-$bot-$script.err"
    $p = Start-Process -FilePath "python" -ArgumentList "`"$dir\$script`" --bot $bot" -WorkingDirectory $dir `
        -NoNewWindow -PassThru -RedirectStandardOutput $outFile -RedirectStandardError $errFile
    $timedOut = -not $p.WaitForExit($limitSec * 1000)
    if ($timedOut) {
        taskkill /T /F /PID $p.Id 2>&1 | Out-Null     # /T also stops the real python.exe behind the launcher
        $p.WaitForExit(5000) | Out-Null
    }
    $out = @()
    foreach ($f in $outFile, $errFile) {
        if (Test-Path $f) {
            $out += Get-Content $f -Encoding UTF8
            Remove-Item $f -Force -ErrorAction SilentlyContinue
        }
    }
    if ($timedOut) { $out += "STOPPED: $script --bot $bot was still running after $limitSec seconds (stuck?), so it was stopped." }
    return , $out
}

$bots = "main", "risky"
if ([math]::Floor((Get-Date).Minute / 5) % 2 -eq 1) { $bots = "risky", "main" }

$runText = @()
foreach ($bot in $bots) {
    foreach ($script in "trader_ibkr.py", "intraday_momentum.py") {
        $out = Invoke-Limited $script $bot
        if (($out -join "`n") -match "Market closed\. Nothing to do\.") { continue }
        $section = @("===== $(Get-Date) $script --bot $bot =====") + $out
        $section | Out-File -Append -Encoding utf8 $log
        $runText += $section
    }
}

# Telegram alert if this run shows a problem (alerts.py decides; it stays quiet outside market hours)
$runFile = Join-Path ([System.IO.Path]::GetTempPath()) "tradebot-run.txt"
$runText | Out-File -Encoding utf8 $runFile
$alert = python "$dir\alerts.py" --run intraday --file $runFile 2>&1 | ForEach-Object { "$_" }
if ($alert) { @("===== $(Get-Date) alerts.py =====") + $alert | Out-File -Append -Encoding utf8 $log }
Remove-Item $runFile -Force -ErrorAction SilentlyContinue
