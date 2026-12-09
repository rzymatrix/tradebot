# run_study.ps1 - a timed study session: Claude (study-hour skill) works through
# lessons\research_queue.md, tests ideas on past market data, reads research, and turns solid
# findings into lessons and learned skills. Analysis only: it cannot trade or change the bots' code.
#
# Scheduled by setup_schedule.ps1:
#   PaperTraderStudy          01:45 Kyiv Tue-Sat (after each trading day), 60 minutes
#   PaperTraderStudyWeekend   06:00 Kyiv Sat and Sun, 180 minutes (waits if Saturday's 1-hour
#                             session is still running)
#   PaperTraderLab            03:00 Kyiv every day, 60 minutes, -Skill strategy-lab: the strategy lab
#                             (invents and tests new strategies) and the tournament's critic
# If Claude finishes early it is started again with the time left, so the whole time is used.

param([int]$Minutes = 60, [ValidateSet("study-hour", "strategy-lab")][string]$Skill = "study-hour")

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
# Use the installed Python, not the Microsoft Store "python" alias: an App Installer update on
# 09 Dec put that alias first in PATH and every run failed with "Python was not found".
$pyBin = Join-Path $env:LOCALAPPDATA "Python\bin"
if (Test-Path "$pyBin\python.exe") { $env:PATH = "$pyBin;$env:PATH" }
Set-Location $dir
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
New-Item -ItemType Directory -Force "$dir\logs", "$dir\lessons\study", "$dir\lessons\research", "$dir\research", "$dir\lessons\strategies" | Out-Null
$lab = $Skill -eq "strategy-lab"
$log = "$dir\logs\$(if ($lab) { 'lab' } else { 'study' })-$(Get-Date -Format yyyy-MM-dd).log"
"===== $(Get-Date) $Skill session, $Minutes minutes =====" | Out-File -Append -Encoding utf8 $log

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
    ConvertTo-Json | ForEach-Object { [IO.File]::WriteAllText("$dir\lessons\study\session.json", $_) }  # no BOM

$tools = "Read,Glob,Grep,Skill,WebSearch,WebFetch,Edit(lessons/**),Edit(research/**),Bash(python study_tools.py:*)"
if ($lab) {
    # the tournament: fill yesterday's virtual orders at the official close, then propose moves
    # for the critic (the first step of the strategy-lab skill)
    foreach ($c in "settle", "decide") {
        "--- tournament.py $c ---" | Out-File -Append -Encoding utf8 $log
        python "$dir\tournament.py" $c 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
    }
    $tools += ",Edit(strategies/lab_*.py),Bash(python tournament.py check),Bash(python tournament.py scoreboard)"
}
$round = 0
while (($deadline - (Get-Date)).TotalMinutes -gt 10 -and $round -lt 8) {
    $round++
    $left = [int]($deadline - (Get-Date)).TotalMinutes
    $prompt = if ($round -eq 1) {
        "Use the $Skill skill. This session has $left minutes; use all of it."
    } elseif ($lab) {
        "Use the strategy-lab skill and continue this lab session: $left minutes are left. Read lessons/strategies/scoreboard.md and today's notes in lessons/strategies/ to see what was already done (the critic step is done if lessons/tournament/critic-<today>.json exists), then carry on. Update the session's telegram file at the end."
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

$extra = ""
if ($lab) {
    # carry out the tournament's moves: switch-offs at once, promotions only if the critic approved
    "--- tournament.py apply ---" | Out-File -Append -Encoding utf8 $log
    $applied = @(python "$dir\tournament.py" apply 2>&1 | ForEach-Object { "$_" })
    $applied | Out-File -Append -Encoding utf8 $log
    $short = @(python "$dir\tournament.py" short 2>&1 | ForEach-Object { "$_" })
    $moves = @($applied | Where-Object { $_ -match '->|NOT applied' })
    $extra = "`n" + (($short + $moves) -join "`n")
}

# send the session's summary (or say that none was written)
$used = [int]((Get-Date) - $start).TotalMinutes
$pattern = if ($lab) { "telegram-lab-*.txt" } else { "telegram-2*.txt" }
$msg = Get-ChildItem "$dir\lessons\study\$pattern" -ErrorAction SilentlyContinue |
    Where-Object { $_.LastWriteTime -ge $start } | Sort-Object LastWriteTime | Select-Object -Last 1
$text = if ($msg) { (Get-Content $msg.FullName -Raw -Encoding UTF8).TrimEnd() } else {
    "Tradebot $Skill session ($used min) wrote no summary. See $log." }
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) "tradebot-$Skill-msg.txt"
[System.IO.File]::WriteAllText($tmp, $text + $extra, (New-Object System.Text.UTF8Encoding $false))
python -c "import sys; from daily_report import telegram_send; telegram_send(open(sys.argv[1], encoding='utf-8').read())" $tmp 2>&1 |
    ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
Remove-Item $tmp -Force -ErrorAction SilentlyContinue
"===== done after $used minutes =====" | Out-File -Append -Encoding utf8 $log
