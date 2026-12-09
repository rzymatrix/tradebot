# run_improve.ps1 - started by Windows Task Scheduler at 00:05 Kyiv after each US trading day.
# Claude (nightly-improve skill) tries to improve the intraday bot's rules in strategy_intraday.py
# and backtests the change; improve_gate.py keeps it (git commit + tag auto-<date>) only if it is
# better on both halves of the price history, and undoes earlier changes that did worse live.
# The result is sent to Telegram. Saved version before this started: tag baseline-2026-12-07.

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
# Use the installed Python, not the Microsoft Store "python" alias: an App Installer update on
# 09 Dec put that alias first in PATH and every run failed with "Python was not found".
$pyBin = Join-Path $env:LOCALAPPDATA "Python\bin"
if (Test-Path "$pyBin\python.exe") { $env:PATH = "$pyBin;$env:PATH" }
Set-Location $dir
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
New-Item -ItemType Directory -Force "$dir\logs", "$dir\lessons\improve" | Out-Null
$log = "$dir\logs\improve-$(Get-Date -Format yyyy-MM-dd).log"
"===== $(Get-Date) =====" | Out-File -Append -Encoding utf8 $log

# only after a trading day (the bots ran yesterday)
$yesterday = (Get-Date).AddDays(-1).ToString("yyyy-MM-dd")
if (-not (Test-Path "$dir\logs\intraday-$yesterday.log")) {
    "No trading on $yesterday - nothing to improve." | Out-File -Append -Encoding utf8 $log
    exit 0
}

# while the last kept change is still being checked on live days, no new change can be kept:
# update the prices, check that change (confirm / undo), and don't start Claude (saves usage)
python "$dir\improve_gate.py" status 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
$waiting = $LASTEXITCODE -eq 3
if ($waiting) {
    foreach ($c in "prepare", "watch") {
        python "$dir\improve_gate.py" $c 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
    }
}

$out = Join-Path ([System.IO.Path]::GetTempPath()) "tradebot-improve.out"
$err = Join-Path ([System.IO.Path]::GetTempPath()) "tradebot-improve.err"
$claudeArgs = '-p "Use the nightly-improve skill to try to improve the intraday rules tonight. Follow its steps and limits exactly." ' +
    '--allowedTools "Read,Glob,Grep,Skill,Edit(strategy_intraday.py),Edit(lessons/**),Bash(python improve_gate.py:*),Bash(python backtest.py:*)"'
if (-not $waiting) {
    $p = Start-Process -FilePath (Get-Command claude).Source -ArgumentList $claudeArgs -WorkingDirectory $dir `
        -NoNewWindow -PassThru -RedirectStandardOutput $out -RedirectStandardError $err
    if (-not $p.WaitForExit(80 * 60000)) {
        taskkill /T /F /PID $p.Id 2>&1 | Out-Null
        "The improvement run was still going after 80 minutes, so it was stopped." | Out-File -Append -Encoding utf8 $log
    }
}
foreach ($f in $out, $err) {
    if (Test-Path $f) { Get-Content $f -Encoding UTF8 | Out-File -Append -Encoding utf8 $log; Remove-Item $f -Force }
}

# always: undo anything not applied and write the message (also if Claude failed or was stopped)
python "$dir\improve_gate.py" finish 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
$msg = "$dir\lessons\improve\telegram-$(Get-Date -Format yyyy-MM-dd).txt"
if (Test-Path $msg) {
    python -c "import sys; from daily_report import telegram_send; telegram_send(open(sys.argv[1], encoding='utf-8').read())" $msg 2>&1 |
        ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
}
