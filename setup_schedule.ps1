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
# Remove with: Unregister-ScheduledTask -TaskName PaperTrader,PaperTraderIntraday,PaperTraderReport,PaperTraderPreCheck -Confirm:$false

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$days = "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"

function New-PsAction($file) {
    New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $dir `
        -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$dir\$file`""
}

# Market analysis: 16:35, then every 60 minutes until 22:35 (7 runs; US close is 23:00 Kyiv).
# IgnoreNew + a 55-minute limit mean two analyses never run at the same time.
$daily = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At "16:35"
$dailyRep = New-ScheduledTaskTrigger -Once -At "16:35" `
    -RepetitionInterval (New-TimeSpan -Minutes 60) -RepetitionDuration (New-TimeSpan -Hours 6 -Minutes 1)
$daily.Repetition = $dailyRep.Repetition
$dailySettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 55) `
    -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "PaperTrader" -Action (New-PsAction "run_daily.ps1") `
    -Trigger $daily -Settings $dailySettings -Force | Out-Null

# Every 5 minutes during the US session (window is wider than needed on purpose)
$intra = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At "15:30"
$rep = New-ScheduledTaskTrigger -Once -At "15:30" `
    -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Hours 8 -Minutes 29)
$intra.Repetition = $rep.Repetition
$intraSettings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 4) `
    -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "PaperTraderIntraday" -Action (New-PsAction "run_intraday.ps1") `
    -Trigger $intra -Settings $intraSettings -Force | Out-Null

# End-of-day report to Telegram, 10 minutes after the US close
$report = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At "23:10"
$reportSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName "PaperTraderReport" -Action (New-PsAction "run_report.ps1") `
    -Trigger $report -Settings $reportSettings -Force | Out-Null

# Pre-market check to Telegram, 10 minutes before the US open. Two triggers because the open is
# 16:30 Kyiv most of the year but 15:30 for a few weeks around the clock changes; the script
# itself only acts when the open is 5-15 minutes away.
$preTriggers = @(
    (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At "15:20"),
    (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At "16:20")
)
$preSettings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "PaperTraderPreCheck" -Action (New-PsAction "run_precheck.ps1") `
    -Trigger $preTriggers -Settings $preSettings -Force | Out-Null

Get-ScheduledTask -TaskName PaperTrader, PaperTraderIntraday, PaperTraderReport, PaperTraderPreCheck | Format-Table TaskName, State
"Created: PaperTrader (weekdays hourly 16:35-22:35), PaperTraderIntraday (weekdays every 5 min, 15:30-23:59), PaperTraderReport (weekdays 23:10, Telegram) and PaperTraderPreCheck (10 min before the open, Telegram)."
