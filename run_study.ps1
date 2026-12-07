# run_study.ps1 - a timed study session: Claude (study-hour skill) works through
# lessons\research_queue.md, tests ideas on past market data, reads research, and turns solid
# findings into lessons and learned skills. Analysis only: it cannot trade or change the bots' code.
#
# Scheduled by setup_schedule.ps1:
#   PaperTraderStudy          01:45 Kyiv Tue-Sat (after each trading day), 60 minutes
#   PaperTraderStudyWeekend   06:00 Kyiv Sat and Sun, 180 minutes (waits if Saturday's 1-hour
#                             session is still running)
# If Claude finishes early it is started again with the time left, so the whole time is used.

param([int]$Minutes = 60)

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $dir
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
New-Item -ItemType Directory -Force "$dir\logs", "$dir\lessons\study", "$dir\lessons\research", "$dir\research" | Out-Null
$log = "$dir\logs\study-$(Get-Date -Format yyyy-MM-dd).log"
"===== $(Get-Date) study session, $Minutes minutes =====" | Out-File -Append -Encoding utf8 $log

# don't overlap the nightly review, the improvement run or another study session (all write
# lessons\); wait up to 60 minutes for them
for ($i = 0; $i -lt 60; $i++) {
    $busy = Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
        Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -match 'run_(improve|review|study)\.ps1' }
    if (-not $busy) { break }
    Start-Sleep 60
}

$start = Get-Date
$deadline = $start.AddMinutes($Minutes)
@{ start = $start.ToString("s"); deadline = $deadline.ToString("s"); minutes = $Minutes } |
    ConvertTo-Json | Out-File -Encoding utf8 "$dir\lessons\study\session.json"

$tools = "Read,Glob,Grep,Skill,WebSearch,WebFetch,Edit(lessons/**),Edit(research/**),Bash(python study_tools.py:*)"
$round = 0
while (($deadline - (Get-Date)).TotalMinutes -gt 10 -and $round -lt 8) {
    $round++
    $left = [int]($deadline - (Get-Date)).TotalMinutes
    $prompt = if ($round -eq 1) {
        "Use the study-hour skill. This session has $left minutes; use all of it."
    } else {
        "Use the study-hour skill and continue this study session: $left minutes are left. Read lessons/research_queue.md and today's notes in lessons/research/ to see what was already done, then carry on with the next question. Update the session's telegram file at the end."
    }
    $out = Join-Path ([System.IO.Path]::GetTempPath()) "tradebot-study.out"
    $err = Join-Path ([System.IO.Path]::GetTempPath()) "tradebot-study.err"
    $claudeArgs = "-p `"$prompt`" --allowedTools `"$tools`""
    "--- round $round, $left minutes left ---" | Out-File -Append -Encoding utf8 $log
    $p = Start-Process -FilePath (Get-Command claude).Source -ArgumentList $claudeArgs -WorkingDirectory $dir `
        -NoNewWindow -PassThru -RedirectStandardOutput $out -RedirectStandardError $err
    if (-not $p.WaitForExit(($left + 3) * 60000)) {
        taskkill /T /F /PID $p.Id 2>&1 | Out-Null
        "Stopped at the end of the session." | Out-File -Append -Encoding utf8 $log
    }
    foreach ($f in $out, $err) {
        if (Test-Path $f) { Get-Content $f -Encoding UTF8 | Out-File -Append -Encoding utf8 $log; Remove-Item $f -Force }
    }
    if ($p.ExitCode -ne 0 -and ((Get-Date) - $start).TotalMinutes -lt 2) { break }   # Claude failing at once: don't loop
}

# send the session's summary (or say that none was written)
$used = [int]((Get-Date) - $start).TotalMinutes
$msg = Get-ChildItem "$dir\lessons\study\telegram-*.txt" -ErrorAction SilentlyContinue |
    Where-Object { $_.LastWriteTime -ge $start } | Sort-Object LastWriteTime | Select-Object -Last 1
if ($msg) {
    python -c "import sys; from daily_report import telegram_send; telegram_send(open(sys.argv[1], encoding='utf-8').read())" $msg.FullName 2>&1 |
        ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
} else {
    python -c "import sys; from daily_report import telegram_send; telegram_send(sys.argv[1])" "Tradebot study session ($used min) wrote no summary. See logs\study-$(Get-Date -Format yyyy-MM-dd).log." 2>&1 |
        ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
}
"===== done after $used minutes =====" | Out-File -Append -Encoding utf8 $log
