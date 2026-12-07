# run_daily.ps1 - started by Windows Task Scheduler every weekday at 16:35 Kyiv time,
# then every 60 minutes until 22:35. Each run rewrites watchlist.json.
# Step 1: Claude builds today's watchlist with the trading skills (analysis only).
# Step 2: trader_ibkr.py places/manages paper orders with fixed rules via IB Gateway.
# Your computer must be on and IB Gateway open and logged in to the PAPER account.

$trader = "trader_ibkr.py"   # use "trader.py" to go back to Alpaca

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $dir
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8     # read UTF-8 output (emoji, Cyrillic) correctly
New-Item -ItemType Directory -Force "$dir\logs" | Out-Null
$log = "$dir\logs\$(Get-Date -Format yyyy-MM-dd).log"

# Load keys saved with setx (scheduled tasks may not see a fresh environment)
foreach ($k in "ALPACA_API_KEY","ALPACA_SECRET_KEY","FMP_API_KEY") {
    Set-Item "env:$k" ([Environment]::GetEnvironmentVariable($k, "User"))
}

"===== $(Get-Date) =====" | Out-File -Append -Encoding utf8 $log

# Skip weekends/holidays and stop early if IB Gateway is unreachable
python "$dir\$trader" --check-open 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
if ($LASTEXITCODE -ne 0) {
    "Market closed or broker unreachable (is IB Gateway running?) - nothing to do today." | Out-File -Append -Encoding utf8 $log
    exit 0
}

# Step 1 - Claude: analysis only. It may run Python scripts and read/write files,
# but is not given curl, so it cannot reach the broker.
"--- Step 1: Claude builds watchlist ---" | Out-File -Append -Encoding utf8 $log
function Invoke-Analysis {
    claude -p "Use the paper-watchlist-builder skill to write today's watchlist.json and watchlist_risky.json in this folder. Do not place any orders." `
        --allowedTools "Read,Write,Edit,Glob,Grep,Skill,Bash(python:*),Bash(py:*),Bash(ls:*),Bash(mkdir:*),Bash(cat:*)" `
        2>&1 | ForEach-Object { "$_" }
}
function Test-Written($since) {     # both watchlists rewritten by this run?
    foreach ($f in "watchlist.json", "watchlist_risky.json") {
        if (-not (Test-Path "$dir\$f") -or (Get-Item "$dir\$f").LastWriteTime -lt $since) { return $false }
    }
    return $true
}
$start = Get-Date
$claudeOut = Invoke-Analysis
$claudeOut | Out-File -Append -Encoding utf8 $log
# Automatic fix: if the analysis didn't write both watchlists (Claude error, usage limit, ...),
# wait a minute and try once more instead of leaving the bots on the old list for an hour.
if (-not (Test-Written $start)) {
    "--- The analysis didn't update both watchlists; retrying once in 60 seconds ---" | Out-File -Append -Encoding utf8 $log
    Start-Sleep 60
    $claudeOut = Invoke-Analysis
    $claudeOut | Out-File -Append -Encoding utf8 $log
    if (Test-Written $start) {
        $claudeOut = @($claudeOut) + "AUTO-FIXED: the market analysis failed once and worked on the retry."
    }
}

# Telegram alert if either watchlist wasn't updated today (and "fixed" once it is again)
$outFile = Join-Path ([System.IO.Path]::GetTempPath()) "tradebot-analysis.txt"
$claudeOut | Out-File -Encoding utf8 $outFile
python "$dir\alerts.py" --run analysis --file $outFile 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
Remove-Item $outFile -Force -ErrorAction SilentlyContinue

# Step 2 - trading is done by run_intraday.ps1 (scheduled every 5 minutes), which picks up
# the new watchlist.json on its next run. Not run here, so two traders never overlap.
"--- Step 2: handled by run_intraday.ps1 (every 5 minutes) ---" | Out-File -Append -Encoding utf8 $log
