# setup_schedule.ps1 - run once to create both weekday scheduled tasks.
#
# PaperTrader          16:35 Kyiv (= 9:35 New York), then every 60 minutes until 22:35: Claude
#                      analyses the market and rewrites watchlist.json (run_daily.ps1).
# PaperTraderIntraday  every 5 minutes, 15:30-23:59 Kyiv: trader_ibkr.py and intraday_momentum.py
#                      place/manage paper orders for both bots, main and risky (run_intraday.ps1).
#                      They check IBKR's own market hours themselves, so the
#                      wide window covers the weeks when US/EU clocks change on different dates.
#
# For a few weeks in March and Oct/Nov the US and Europe change clocks on different dates;
# adjust the PaperTrader time then if needed.
# PaperTraderReport    23:10 Kyiv: end-of-day account report to Telegram (run_report.ps1).
# PaperTraderPreCheck  10 minutes before the US open: health check to Telegram (run_precheck.ps1).
# PaperTraderReview   23:25 Kyiv: Claude reviews the day and updates lessons\LESSONS.md (run_review.ps1).
# PaperTraderImprove  00:05 Kyiv Tue-Sat: Claude tries to improve the intraday rules, gated by a backtest (run_improve.ps1).
# PaperTraderStudy    01:45 Kyiv Tue-Sat: 1-hour study session (run_study.ps1 -Minutes 60).
# PaperTraderStudyWeekend 06:00 Kyiv Sat and Sun: 3-hour study session (run_study.ps1 -Minutes 180).
# PaperTraderLab      03:00 Kyiv daily: 1-hour strategy lab + tournament critic (run_study.ps1 -Skill strategy-lab).
# PaperTraderTournament every 10 min 19:20-22:50 Kyiv weekdays: strategy tournament near the close
#                       (run_tournament.ps1; acts once, 18-35 min before the exchange close).
# PaperTraderGateway  at Windows sign-in: starts IB Gateway through IBC (start_gateway.ps1).
# Remove with: Unregister-ScheduledTask -TaskName PaperTrader,PaperTraderIntraday,PaperTraderReport,PaperTraderPreCheck,PaperTraderReview,PaperTraderGateway,PaperTraderImprove,PaperTraderStudy,PaperTraderStudyWeekend,PaperTraderLab,PaperTraderTournament -Confirm:$false

param([string[]]$Only)     # e.g. -Only PaperTraderReport re-creates just that task (used by the self-repair)

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Only = @($Only | ForEach-Object { $_ -split "," } | Where-Object { $_ })
function Want($name) { -not $Only -or $Only -contains $name }
$days = "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"

function New-PsAction($file) {
    New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $dir `
        -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$dir\$file`""
}

# Market analysis: 16:35, then every 60 minutes until 22:35 (7 runs; US close is 23:00 Kyiv).
# (3 runs every 2 hours on 09 Dec only; back to hourly at the user's request.)
# IgnoreNew + a 55-minute limit mean two analyses never run at the same time.
$daily = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At "16:35"
$dailyRep = New-ScheduledTaskTrigger -Once -At "16:35" `
    -RepetitionInterval (New-TimeSpan -Minutes 60) -RepetitionDuration (New-TimeSpan -Hours 6 -Minutes 1)
$daily.Repetition = $dailyRep.Repetition
$dailySettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 55) `
    -MultipleInstances IgnoreNew
if (Want "PaperTrader") { Register-ScheduledTask -TaskName "PaperTrader" -Action (New-PsAction "run_daily.ps1") `
    -Trigger $daily -Settings $dailySettings -Force | Out-Null }

# Every 5 minutes during the US session (window is wider than needed on purpose)
$intra = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At "15:30"
$rep = New-ScheduledTaskTrigger -Once -At "15:30" `
    -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Hours 8 -Minutes 29)
$intra.Repetition = $rep.Repetition
$intraSettings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 4) `
    -MultipleInstances IgnoreNew
if (Want "PaperTraderIntraday") { Register-ScheduledTask -TaskName "PaperTraderIntraday" -Action (New-PsAction "run_intraday.ps1") `
    -Trigger $intra -Settings $intraSettings -Force | Out-Null }

# End-of-day report to Telegram, 10 minutes after the US close
$report = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At "23:10"
$reportSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
if (Want "PaperTraderReport") { Register-ScheduledTask -TaskName "PaperTraderReport" -Action (New-PsAction "run_report.ps1") `
    -Trigger $report -Settings $reportSettings -Force | Out-Null }

# Pre-market check to Telegram, 10 minutes before the US open. Two triggers because the open is
# 16:30 Kyiv most of the year but 15:30 for a few weeks around the clock changes; the script
# itself only acts when the open is 5-15 minutes away.
$preTriggers = @(
    (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At "15:20"),
    (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At "16:20")
)
$preSettings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew
if (Want "PaperTraderPreCheck") { Register-ScheduledTask -TaskName "PaperTraderPreCheck" -Action (New-PsAction "run_precheck.ps1") `
    -Trigger $preTriggers -Settings $preSettings -Force | Out-Null }

# Nightly self-review: Claude reviews the day and updates lessons\LESSONS.md, summary to Telegram
$review = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At "23:25"
$reviewSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 50) -MultipleInstances IgnoreNew
if (Want "PaperTraderReview") { Register-ScheduledTask -TaskName "PaperTraderReview" -Action (New-PsAction "run_review.ps1") `
    -Trigger $review -Settings $reviewSettings -Force | Out-Null }

# Nightly self-improvement of the intraday rules, after each trading day (00:05 Kyiv, Tue-Sat)
$improve = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Tuesday, Wednesday, Thursday, Friday, Saturday -At "00:05"
$improveSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 90) -MultipleInstances IgnoreNew
if (Want "PaperTraderImprove") { Register-ScheduledTask -TaskName "PaperTraderImprove" -Action (New-PsAction "run_improve.ps1") `
    -Trigger $improve -Settings $improveSettings -Force | Out-Null }

# Study sessions: 1 hour after each trading day, 3 hours on Saturday and Sunday nights
function New-StudyAction($min) {
    New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $dir `
        -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$dir\run_study.ps1`" -Minutes $min"
}
$study = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Tuesday, Wednesday, Thursday, Friday, Saturday -At "01:45"
$studySettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 110) -MultipleInstances IgnoreNew
if (Want "PaperTraderStudy") { Register-ScheduledTask -TaskName "PaperTraderStudy" -Action (New-StudyAction 60) `
    -Trigger $study -Settings $studySettings -Force | Out-Null }
$studyWe = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Saturday, Sunday -At "06:00"
$studyWeSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 230) -MultipleInstances IgnoreNew
if (Want "PaperTraderStudyWeekend") { Register-ScheduledTask -TaskName "PaperTraderStudyWeekend" -Action (New-StudyAction 180) `
    -Trigger $studyWe -Settings $studyWeSettings -Force | Out-Null }

# Strategy lab: 1 hour every day at 03:00 (invents and tests new strategies; the tournament's critic)
$labAction = New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $dir `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$dir\run_study.ps1`" -Minutes 60 -Skill strategy-lab"
$labTrigger = New-ScheduledTaskTrigger -Daily -At "03:00"
if (Want "PaperTraderLab") { Register-ScheduledTask -TaskName "PaperTraderLab" -Action $labAction `
    -Trigger $labTrigger -Settings $studySettings -Force | Out-Null }

# Strategy tournament: signals and market-on-close orders 18-35 minutes before the US close.
# Starts every 10 minutes from 19:20 to 22:50 Kyiv; the scripts check the exchange calendar and act
# once, so half days (13:00 New York = 20:00 Kyiv) and the clock-change weeks are covered.
$tourTriggers = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At "19:20"
$tourRep = New-ScheduledTaskTrigger -Once -At "19:20" `
    -RepetitionInterval (New-TimeSpan -Minutes 10) -RepetitionDuration (New-TimeSpan -Hours 3 -Minutes 31)
$tourTriggers.Repetition = $tourRep.Repetition
$tourSettings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew
if (Want "PaperTraderTournament") { Register-ScheduledTask -TaskName "PaperTraderTournament" -Action (New-PsAction "run_tournament.ps1") `
    -Trigger $tourTriggers -Settings $tourSettings -Force | Out-Null }

# Start IB Gateway through IBC when you sign in to Windows (does nothing until IBC has your login)
$logon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$gwSettings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew
if (Want "PaperTraderGateway") { Register-ScheduledTask -TaskName "PaperTraderGateway" -Action (New-PsAction "start_gateway.ps1") `
    -Trigger $logon -Settings $gwSettings -Force | Out-Null }

Get-ScheduledTask -TaskName PaperTrader, PaperTraderIntraday, PaperTraderReport, PaperTraderPreCheck, PaperTraderReview, PaperTraderGateway, PaperTraderImprove, PaperTraderStudy, PaperTraderStudyWeekend, PaperTraderLab, PaperTraderTournament | Format-Table TaskName, State
"Created: PaperTrader (weekdays hourly 16:35-22:35), PaperTraderIntraday (weekdays every 5 min, 15:30-23:59), PaperTraderReport (weekdays 23:10, Telegram) PaperTraderPreCheck (10 min before the open, Telegram), PaperTraderReview (weekdays 23:25), PaperTraderImprove (00:05 Tue-Sat), PaperTraderStudy (01:45 Tue-Sat, 1 h), PaperTraderStudyWeekend (Sat/Sun 06:00, 3 h), PaperTraderLab (daily 03:00, 1 h), PaperTraderTournament (once, 18-35 min before the US close) and PaperTraderGateway (at sign-in)."
