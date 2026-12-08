# start_gateway.ps1 - start IB Gateway through IBC, which logs in to the PAPER account by itself
# and handles the nightly restart and the weekly full login.
#
# Started by the PaperTraderGateway task when you sign in to Windows, and by run_intraday.ps1
# whenever no IB Gateway is running, or an IBC-started one has hung for 10+ minutes without
# serving the API (port 4002), which it closes first. Does nothing if Gateway is working, or if IBC has
# no login yet: put your paper username and password in ibc\config.ini yourself
# (IbLoginId= and IbPassword=). That file is in .gitignore and never committed.
#
# Prints one line saying what it did. Exit code 0 = started, 1 = nothing started.

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ibc = "$dir\ibc"

function Test-GatewayRunning {
    # Gateway started by hand runs as ibgateway.exe; started through IBC it runs as java.exe
    if (Get-NetTCPConnection -LocalPort 4002 -State Listen -ErrorAction SilentlyContinue) { return $true }
    $procs = Get-CimInstance Win32_Process -Filter "Name='ibgateway.exe' or Name='java.exe' or Name='javaw.exe'"
    return [bool]($procs | Where-Object { $_.Name -eq 'ibgateway.exe' -or $_.CommandLine -match 'ibgateway|ibcalpha' })
}

function Test-IbcReady {
    if (-not (Test-Path "$ibc\StartGateway.bat")) { return "IBC is not installed in $ibc." }
    # -Quiet only answers yes/no, so the password itself is never read into the log
    $hasLogin = (Select-String "$ibc\config.ini" -Pattern '^IbLoginId=\S' -Quiet) -and
                (Select-String "$ibc\config.ini" -Pattern '^IbPassword=\S' -Quiet)
    if (-not $hasLogin) { return "IBC has no paper login in ibc\config.ini yet, so IB Gateway can't be started automatically." }
    if (-not (Select-String "$ibc\config.ini" -Pattern '^TradingMode=paper\s*$' -Quiet)) {
        return "ibc\config.ini is not set to TradingMode=paper - refusing to start."
    }
    return $null
}

function Test-NoScreen {
    # A disconnected Windows session (Remote Desktop window closed without signing out) has no
    # screen; Gateway can't open its windows there, so starting or restarting it can't work.
    $me = @(quser 2>$null) | Where-Object { $_ -match '^>' }
    return [bool]($me -match '\sDisc\s')
}
$noScreen = "This Windows session is disconnected (e.g. Remote Desktop closed without signing out), so IB Gateway has no screen and can't start. Connect to the PC again (Remote Desktop or sign in at it)."

$why = "IB Gateway wasn't running"
if (Test-GatewayRunning) {
    # Hung Gateway: started through IBC more than 10 minutes ago but still not serving the API port.
    # Seen after Gateway's own nightly restart at 23:45 (IBC relaunches it, its main window is never
    # created, and the bots can't connect until someone restarts it). A login takes under a minute,
    # so 10 minutes never interrupts one. A Gateway started by hand is never touched.
    $listening = Get-NetTCPConnection -LocalPort 4002 -State Listen -ErrorAction SilentlyContinue
    $ibcProcs = @(Get-CimInstance Win32_Process -Filter "Name='java.exe' or Name='javaw.exe'" |
        Where-Object { $_.CommandLine -match 'ibcalpha' })
    $old = @($ibcProcs | Where-Object { $_.CreationDate -lt (Get-Date).AddMinutes(-10) })
    if ($listening -or -not $ibcProcs -or $old.Count -ne $ibcProcs.Count -or (Test-IbcReady)) {
        "IB Gateway is already running."
        exit 1
    }
    if (Test-NoScreen) { $noScreen; exit 1 }
    $since = ($old | Sort-Object CreationDate | Select-Object -Last 1).CreationDate.ToString('dd MMM HH:mm', [Globalization.CultureInfo]::InvariantCulture)
    foreach ($p in $old) {
        # stop the StartGateway.bat window too, so it doesn't relaunch the hung copy
        $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($p.ParentProcessId)" -ErrorAction SilentlyContinue
        if ($parent -and $parent.CommandLine -match 'StartGateway\.bat') { taskkill /T /F /PID $parent.ProcessId 2>&1 | Out-Null }
        taskkill /T /F /PID $p.ProcessId 2>&1 | Out-Null
    }
    Start-Sleep 5
    $why = "IB Gateway had hung since $since (running, but not serving the bots on port 4002), so it was closed"
}
$notReady = Test-IbcReady
if ($notReady) {
    $notReady
    exit 1
}
if (Test-NoScreen) { $noScreen; exit 1 }

Start-Process -FilePath "$ibc\StartGateway.bat" -ArgumentList "/INLINE" -WorkingDirectory $ibc -WindowStyle Minimized
"$why, and started again through IBC (it logs in to the paper account by itself)."
exit 0
