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

param(
    [int]$limitSec = 50,    # 4 scripts x 50 s stays inside the task's 4-minute limit
    [int]$staleMin = 3      # a bot script older than this when a run starts is left over and stuck
)

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
# Use the installed Python, not the Microsoft Store "python" alias: an App Installer update on
# 09 Dec put that alias first in PATH and every run failed with "Python was not found".
$pyBin = Join-Path $env:LOCALAPPDATA "Python\bin"
if (Test-Path "$pyBin\python.exe") { $env:PATH = "$pyBin;$env:PATH" }
Set-Location $dir
New-Item -ItemType Directory -Force "$dir\logs" | Out-Null
$log = "$dir\logs\intraday-$(Get-Date -Format yyyy-MM-dd).log"
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8     # read python's UTF-8 output correctly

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
    if ($timedOut) { $out += "STOPPED: $script --bot $bot was stuck for $limitSec seconds, so it was stopped (the next run starts fresh)." }
    return , $out
}

# Automatic fix: a bot script left over from an earlier run (e.g. after its runner was killed)
# still holds its IBKR client id and blocks every later run. Stop any that is older than 3 minutes.
$runText = @()
$stale = Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object {
    $_.CommandLine -match [regex]::Escape($dir) + '\\(trader_ibkr|intraday_momentum)\.py' -and
    $_.CreationDate -lt (Get-Date).AddMinutes(-$staleMin)
}
$staleIds = @($stale | ForEach-Object { $_.ProcessId })
foreach ($p in $stale | Where-Object { $staleIds -notcontains $_.ParentProcessId }) {   # the launcher takes its child with it
    $what = ($p.CommandLine -replace '^.*\\(\w+\.py)', '$1' -replace '"', '').Trim()
    taskkill /T /F /PID $p.ProcessId 2>&1 | Out-Null
    $runText += "AUTO-FIXED: stopped a stuck $what left over since $($p.CreationDate.ToString('HH:mm'))."
}

# Automatic fix: extra IB Gateway windows (e.g. left by a nightly auto-restart that never logged in)
# waste memory and can confuse a restart. If one Gateway is serving the API port, close every
# other Gateway older than 10 minutes. With no Gateway on the port nothing is closed, so a login
# or restart in progress is never interrupted.
$apiPid = (Get-NetTCPConnection -LocalPort 4002 -State Listen -ErrorAction SilentlyContinue |
    Select-Object -First 1).OwningProcess
if ($apiPid) {
    $extra = Get-CimInstance Win32_Process -Filter "Name='ibgateway.exe'" | Where-Object {
        $_.ProcessId -ne $apiPid -and $_.CreationDate -lt (Get-Date).AddMinutes(-10)
    }
    foreach ($g in $extra) {
        taskkill /T /F /PID $g.ProcessId 2>&1 | Out-Null
        $runText += "AUTO-FIXED: closed an extra IB Gateway window that wasn't serving the bots (opened $($g.CreationDate.ToString('dd MMM HH:mm', [Globalization.CultureInfo]::InvariantCulture)))."
    }
}
# Automatic fix: no IB Gateway running at all -> start it through IBC (if you gave IBC the login)
$msg = & "$dir\start_gateway.ps1"      # does nothing if Gateway is running (by hand or through IBC)
if ($LASTEXITCODE -eq 0) { $runText += "AUTO-FIXED: $msg" }
if ($runText) { @("===== $(Get-Date) cleanup =====") + $runText | Out-File -Append -Encoding utf8 $log }

$bots = "main", "risky"
if ([math]::Floor((Get-Date).Minute / 5) % 2 -eq 1) { $bots = "risky", "main" }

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
