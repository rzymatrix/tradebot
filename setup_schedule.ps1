# setup_schedule.ps1 - run once to create both weekday scheduled tasks.
#
# PaperTrader          16:35 Kyiv (= 9:35 New York): Claude analyses the market and writes
#                      watchlist.json (run_daily.ps1). Once a day - the analysis uses daily bars.
# PaperTraderIntraday  every 5 minutes, 15:30-23:59 Kyiv: trader_ibkr.py places/manages paper
#                      orders (run_intraday.ps1). It checks IBKR's own market hours itself, so the
#                      wide window covers the weeks when US/EU clocks change on different dates.
#
# For a few weeks in March and Oct/Nov the US and Europe change clocks on different dates;
# adjust the PaperTrader time then if needed.
# Remove with: Unregister-ScheduledTask -TaskName PaperTrader,PaperTraderIntraday -Confirm:$false

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$days = "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"

function New-PsAction($file) {
    New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $dir `
        -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$dir\$file`""
}

# Daily analysis
$daily = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At "16:35"
$dailySettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 1)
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

Get-ScheduledTask -TaskName PaperTrader, PaperTraderIntraday | Format-Table TaskName, State
"Created: PaperTrader (weekdays 16:35) and PaperTraderIntraday (weekdays every 5 min, 15:30-23:59)."
