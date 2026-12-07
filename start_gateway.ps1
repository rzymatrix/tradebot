# start_gateway.ps1 - start IB Gateway through IBC, which logs in to the PAPER account by itself
# and handles the nightly restart and the weekly full login.
#
# Started by the PaperTraderGateway task when you sign in to Windows, and by run_intraday.ps1
# whenever no IB Gateway is running. Does nothing if Gateway is already running, or if IBC has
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

if (Test-GatewayRunning) {
    "IB Gateway is already running."
    exit 1
}
if (-not (Test-Path "$ibc\StartGateway.bat")) {
    "IBC is not installed in $ibc."
    exit 1
}
# -Quiet only answers yes/no, so the password itself is never read into the log
$hasLogin = (Select-String "$ibc\config.ini" -Pattern '^IbLoginId=\S' -Quiet) -and
            (Select-String "$ibc\config.ini" -Pattern '^IbPassword=\S' -Quiet)
if (-not $hasLogin) {
    "IBC has no paper login in ibc\config.ini yet, so IB Gateway can't be started automatically."
    exit 1
}
if (-not (Select-String "$ibc\config.ini" -Pattern '^TradingMode=paper\s*$' -Quiet)) {
    "ibc\config.ini is not set to TradingMode=paper - refusing to start."
    exit 1
}

Start-Process -FilePath "$ibc\StartGateway.bat" -ArgumentList "/INLINE" -WorkingDirectory $ibc -WindowStyle Minimized
"IB Gateway wasn't running, so it was started through IBC (it logs in to the paper account by itself)."
exit 0
