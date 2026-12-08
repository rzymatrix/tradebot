"""
health_check.py - pre-market check of the paper trading bot. READ-ONLY: places no orders.

About 10 minutes before the US open it checks everything the bot needs and sends one
Telegram message: "all OK" with the balance, or a list of what is wrong and how to fix it.

Checks: IB Gateway reachable and logged in to a PAPER account (DU...), the three Windows
scheduled tasks exist and are enabled, the claude CLI is installed, FMP_API_KEY is set,
Yahoo Finance prices load, and there is free disk space.

Run:  python health_check.py            (only acts 5-15 minutes before today's NYSE open;
                                          stays silent on weekends, holidays and other times)
      python health_check.py --force    (check and send now)
      python health_check.py --no-send  (print only)

Scheduled by setup_schedule.ps1 as PaperTraderPreCheck at 15:20 and 16:20 Kyiv, so one of
the two lands 10 minutes before the open in every week of the year (US/EU clock changes
happen on different dates). Telegram settings: see daily_report.py.
"""
import argparse
import datetime as dt
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

from daily_report import env, money, telegram_send

HOST, PORT = "127.0.0.1", 4002
CLIENT_ID = 11                     # 7 trader, 8 intraday, 9 report, 10 --check-open
KYIV = ZoneInfo("Europe/Kyiv")
HERE = Path(__file__).resolve().parent
TASKS = ["PaperTrader", "PaperTraderIntraday", "PaperTraderReport", "PaperTraderPreCheck",
         "PaperTraderReview", "PaperTraderGateway", "PaperTraderImprove",
         "PaperTraderStudy", "PaperTraderStudyWeekend", "PaperTraderLab",
         "PaperTraderTournament"]


def nyse_open_today(now):
    """Today's NYSE open as an aware datetime, or None on weekends/holidays."""
    import pandas_market_calendars as mcal
    day = now.astimezone(ZoneInfo("America/New_York")).date()
    sched = mcal.get_calendar("NYSE").schedule(start_date=day, end_date=day)
    if sched.empty:
        return None
    return sched.iloc[0]["market_open"].to_pydatetime()


def session_disconnected():
    """True if this Windows session is disconnected (no screen, so IB Gateway can't run)."""
    try:
        out = subprocess.run(["quser"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return False
    return any(line.startswith(">") and " Disc " in line for line in out.splitlines())


def check_gateway(problems, info):
    try:
        socket.create_connection((HOST, PORT), timeout=5).close()
    except OSError:
        if session_disconnected():
            problems.append("IB Gateway is not serving the bots (port 4002 refused) because this Windows "
                            "session is disconnected (Remote Desktop closed without signing out): Gateway "
                            "has no screen and can't start. Connect to the PC again; the bots restart "
                            "Gateway within 5-15 minutes.")
        else:
            problems.append("IB Gateway is not running (port 4002 refused). "
                            "Open IB Gateway on the PC and log in to the PAPER account.")
        return
    try:
        from ib_async import IB
        ib = IB()
        ib.connect(HOST, PORT, clientId=CLIENT_ID, timeout=20, readonly=True)
    except Exception as e:
        problems.append(f"IB Gateway is open but the API connection failed ({type(e).__name__}). "
                        "It may be waiting for login, or a restart of IB Gateway is needed.")
        return
    try:
        accounts = ib.managedAccounts()
        if not accounts or not all(a.startswith("DU") for a in accounts):
            problems.append(f"IB Gateway is logged in to {accounts}, not a PAPER (DU...) account. "
                            "The bot will refuse to trade.")
            return
        summary = {v.tag: v.value for v in ib.accountSummary(accounts[0])}
        info.append(f"Account {money(float(summary['NetLiquidation']))}, "
                    f"cash {money(float(summary['TotalCashValue']))}")
        positions = [p for p in ib.positions() if p.position]
        info.append(f"Open positions: {len(positions)}")
        import bots
        ledger = bots.sync_ledger(ib, dry_run=True, log=lambda m: None)
        prices = bots.account_prices(ib, accounts[0])
        for name, cfg in bots.BOTS.items():
            book = bots.Book(name, ledger)
            eq = book.equity(prices)
            info.append(f"{cfg['label']} bot: ${eq:,.2f} ({(eq / book.capital - 1) * 100:+.2f}%), "
                        f"{len(book.positions())} positions")
        for p in bots.reconcile(ib, accounts[0], ledger):
            problems.append(f"Bot books don't match IBKR - {p}. A fill may have been missed "
                            "(PC or IB Gateway off during trading).")
    except Exception as e:
        problems.append(f"Connected to IB Gateway but could not read the account ({type(e).__name__}: {e}).")
    finally:
        ib.disconnect()


def check_tasks(problems, fixed):
    cmd = ("Get-ScheduledTask -TaskName " + ",".join(TASKS) +
           " -ErrorAction SilentlyContinue | ForEach-Object { \"$($_.TaskName)=$($_.State)\" }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                             capture_output=True, text=True, timeout=60).stdout
    except Exception as e:
        problems.append(f"Could not read the Windows scheduled tasks ({e}).")
        return
    states = dict(line.strip().split("=", 1) for line in out.splitlines() if "=" in line)
    missing = [t for t in TASKS if t not in states]
    disabled = [t for t in TASKS if states.get(t) == "Disabled"]
    # Automatic fix: re-create missing tasks and re-enable disabled ones
    if missing:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                        str(HERE / "setup_schedule.ps1"), "-Only", ",".join(missing)],
                       capture_output=True, text=True, timeout=120)
    if disabled:
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Enable-ScheduledTask -TaskName " + ",".join(disabled)],
                       capture_output=True, text=True, timeout=60)
    if missing or disabled:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                             capture_output=True, text=True, timeout=60).stdout
        states = dict(line.strip().split("=", 1) for line in out.splitlines() if "=" in line)
    for t in TASKS:
        if t not in states:
            problems.append(f"Scheduled task {t} is missing and re-creating it failed. "
                            "Run setup_schedule.ps1 as yourself.")
        elif states[t] == "Disabled":
            problems.append(f"Scheduled task {t} is disabled and re-enabling it failed. "
                            "Enable it in Task Scheduler.")
        elif t in missing:
            fixed.append(f"Scheduled task {t} was missing, so it was re-created.")
        elif t in disabled:
            fixed.append(f"Scheduled task {t} was disabled, so it was re-enabled.")


def check_tools(problems):
    if not shutil.which("claude"):
        problems.append("The claude CLI was not found, so the hourly market analysis cannot run.")
    if not env("FMP_API_KEY"):
        problems.append("FMP_API_KEY is not set (setx FMP_API_KEY <key>).")
    free_gb = shutil.disk_usage(HERE).free / 1e9
    if free_gb < 1:
        problems.append(f"Only {free_gb:.1f} GB free on the disk.")


def check_prices(problems):
    try:
        import yfinance as yf
        hist = yf.Ticker("SPY").history(period="5d")
        if hist.empty:
            raise RuntimeError("no data returned")
    except Exception as e:
        problems.append(f"Yahoo Finance prices did not load ({e}). The analysis and intraday "
                        "trader need them.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="run now, whatever the time")
    ap.add_argument("--no-send", action="store_true", help="print only, no Telegram")
    ap.add_argument("--tasks-only", action="store_true",
                    help="only check/repair the scheduled tasks; Telegram only if something was wrong")
    args = ap.parse_args()

    if args.tasks_only:
        problems, fixed = [], []
        check_tasks(problems, fixed)
        text = "\n".join(["\U0001f527 Tradebot fixed a problem by itself:"] + [f"- {m}" for m in fixed] if fixed else [])
        if problems:
            text += ("\n\n" if text else "") + "⚠️ Tradebot problem:\n" + "\n".join(f"- {m}" for m in problems)
        print(text or "Scheduled tasks OK.")
        if text and not args.no_send:
            telegram_send(text)
        return 1 if problems else 0

    now = dt.datetime.now(KYIV)
    opens = nyse_open_today(now)
    if not args.force:
        if opens is None:
            print("No US trading session today. Nothing to check.")
            return 0
        minutes = (opens - now).total_seconds() / 60
        if not 5 <= minutes <= 15:
            print(f"Open is {minutes:.0f} minutes away, not 5-15. Nothing to do now.")
            return 0

    problems, info, fixed = [], [], []
    check_gateway(problems, info)
    check_tasks(problems, fixed)
    check_tools(problems)
    check_prices(problems)

    if fixed:
        info = ["Fixed by itself: " + "; ".join(fixed)] + info
    when = now.strftime("%a %d %b %H:%M")
    open_txt = f" Market opens at {opens.astimezone(KYIV):%H:%M}." if opens else ""
    if problems:
        lines = [f"⚠️ Tradebot pre-market check {when}: {len(problems)} problem(s)"]
        lines += [f"• {p}" for p in problems]
        if info:
            lines += [""] + info
        lines.append(open_txt.strip())
    else:
        lines = [f"✅ Tradebot pre-market check {when}: everything is working.{open_txt}"] + info
    text = "\n".join(l for l in lines if l is not None)
    print(text)

    if not args.no_send:
        try:
            telegram_send(text)
            print("Sent to Telegram.")
        except Exception as e:
            print(f"Telegram send failed: {e}")
            return 1
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
