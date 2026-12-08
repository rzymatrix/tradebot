"""
alerts.py - send a Telegram message when something goes wrong while the bots run. Read-only.

The runners call it after each run:
  run_intraday.ps1   python alerts.py --run intraday --file <this run's output>
  run_daily.ps1      python alerts.py --run analysis --file <Claude's output>

It looks for problems in the output (IB Gateway unreachable, a stuck or crashed script, IBKR
errors, books that don't match IBKR, the market analysis not updating the watchlists) and:
  - sends one message when a problem starts (some only after 2 runs in a row, so a short blip
    doesn't wake you up),
  - reminds you every hour while it lasts,
  - sends "fixed" when it goes away.
It only alerts while the US market is open (plus 10 minutes either side), so the nightly
IB Gateway restart and weekends stay quiet. State is kept in alerts_state.json.

Test without sending:  python alerts.py --run intraday --file some.log --dry-run --any-time
"""
import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
STATE = HERE / "alerts_state.json"
NY = ZoneInfo("America/New_York")
KYIV = ZoneInfo("Europe/Kyiv")
REMIND_EVERY = dt.timedelta(minutes=60)

# IBKR messages that are normal (order cancelled, data farms connected, connection restored, ...)
IGNORE_IB = {202, 399, 1102, 2100, 2104, 2106, 2107, 2108, 2119, 2150, 2158, 10167, 10197}
HEADER = re.compile(r"^===== .*? (\S+\.py --bot \S+) =====$")


def find_problems(text):
    """{key: (message, runs_in_a_row_needed)} for one runner's output."""
    problems = {}
    sections, label = {}, "run"
    for line in text.splitlines():
        m = HEADER.match(line.strip())
        if m:
            label = m.group(1)
            continue
        sections.setdefault(label, []).append(line.rstrip())

    for label, lines in sections.items():
        body = "\n".join(lines)
        if re.search(r"Cannot connect to IB Gateway|API connection failed", body):
            if re.search(r"Error 326|already in use", body):
                problems[f"clientid:{label}"] = (
                    f"{label} couldn't connect: its client id is already in use "
                    f"(another copy may be stuck).", 2)
            else:
                problems["gateway"] = (
                    "IB Gateway isn't reachable on port 4002. Is it open and logged in to the "
                    "paper account?", 2)
        if "not paper accounts" in body:
            problems["notpaper"] = ("IB Gateway is logged in to a non-paper account. The bots "
                                    "refuse to trade until it's the paper account.", 1)
        for line in lines:
            if line.startswith("STOPPED:"):
                # each stop is reported as fixed automatically; a problem only if it keeps happening
                problems[f"stuck:{label}"] = (f"{label} got stuck 3 runs in a row.", 3)
            w = re.search(r"WARNING:?\s*-?\s*(.*)", line)
            if w:
                problems[f"warn:{label}:{w.group(1)[:60]}"] = (f"{label}: {w.group(1)}", 2)
            e = re.match(r"Error (\d+), reqId (-?\d+): (.*)", line)
            if e and int(e.group(1)) not in IGNORE_IB and e.group(1) != "326":
                code = int(e.group(1))
                problems[f"ib{code}:{label}"] = (f"{label}: IBKR error {code}: {e.group(3)[:200]}",
                                                 2 if code == 1100 else 1)
            if "request timed out" in line:
                problems[f"timeout:{label}"] = (f"{label}: IBKR requests are timing out "
                                                f"(connection problems?).", 2)
        if "Traceback (most recent call last)" in body:
            last = next((l for l in reversed(lines) if l.strip()), "")
            problems[f"crash:{label}"] = (f"{label} crashed: {last.strip()[:200]}", 1)
    return problems


def analysis_problems(text, today):
    """The hourly market analysis must leave both watchlists dated today."""
    stale = []
    for name in ("watchlist.json", "watchlist_risky.json"):
        try:
            date = json.loads((HERE / name).read_text(encoding="utf-8")).get("date")
        except (OSError, ValueError):
            date = None
        if date != today.isoformat():
            stale.append(f"{name} ({date or 'missing'})")
    failed = next((l.strip().split(": ", 1)[1] for l in text.splitlines()
                   if l.strip().startswith("ANALYSIS-FAILED:")), None)
    if not stale and not failed:
        return {}
    lines = [l.strip() for l in text.splitlines()
             if l.strip() and not l.strip().startswith(("ANALYSIS-FAILED:", "AUTO-FIXED:"))]
    last = lines[-1] if lines else ""
    msg = failed or "The market analysis didn't update " + ", ".join(stale) + "."
    if last:
        msg += f" Claude's last output: {last[:200]}"
    return {"analysis": (msg, 1)}


def watchlist_age_problem(now):
    """Checked by every 5-minute run: the market analysis (every 2 hours) must refresh the watchlists. Catches an
    analysis that hangs or never runs (on 07 Dec 20:35 it hung and Windows killed it silently)."""
    import pandas_market_calendars as mcal
    day = now.astimezone(NY).date()
    sched = mcal.get_calendar("NYSE").schedule(start_date=day, end_date=day)
    if sched.empty:
        return {}
    opened = sched.iloc[0]["market_open"].to_pydatetime()
    if now < opened + dt.timedelta(minutes=80):    # first analysis runs ~5 min after the open
        return {}
    paths = [HERE / "watchlist.json", HERE / "watchlist_risky.json"]
    newest = max((p.stat().st_mtime for p in paths if p.exists()), default=0)
    age = now - dt.datetime.fromtimestamp(newest, dt.timezone.utc)
    if age <= dt.timedelta(minutes=175):        # runs every 2 hours (3 a day), each up to 55 min
        return {}
    hours = age.total_seconds() / 3600
    when = "never" if not newest else f"{hours:.1f} hours ago"
    return {"analysis-stale": (f"The market analysis last updated the watchlists {when}. "
                               "Is the PaperTrader task running?", 1)}


def market_session(now):
    """True from 10 minutes before the NYSE open to 10 minutes after the close."""
    import pandas_market_calendars as mcal
    day = now.astimezone(NY).date()
    sched = mcal.get_calendar("NYSE").schedule(start_date=day, end_date=day)
    if sched.empty:
        return False
    o = sched.iloc[0]["market_open"].to_pydatetime()
    c = sched.iloc[0]["market_close"].to_pydatetime()
    pad = dt.timedelta(minutes=10)
    return o - pad <= now <= c + pad


def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    tmp.replace(STATE)


def update(state, run, found, now):
    """Update this runner's problems. Returns (new, still, fixed) message lists to send."""
    mine = state.setdefault(run, {})
    new, still, fixed = [], [], []
    for key in list(mine):
        if key not in found:
            p = mine.pop(key)
            if p.get("sent"):
                fixed.append(p["message"])
    for key, (message, needed) in found.items():
        p = mine.setdefault(key, {"since": now.isoformat(timespec="seconds"), "streak": 0})
        p["streak"] += 1
        p["message"] = message
        if p["streak"] < needed:
            continue
        if not p.get("sent"):
            new.append(message)
            p["sent"] = now.isoformat(timespec="seconds")
        elif now - dt.datetime.fromisoformat(p["sent"]) >= REMIND_EVERY:
            since = dt.datetime.fromisoformat(p["since"]).astimezone(KYIV)
            still.append(f"{message} (since {since:%H:%M})")
            p["sent"] = now.isoformat(timespec="seconds")
    return new, still, fixed


def compose(new, still, fixed, now, auto=()):
    stamp = now.astimezone(KYIV).strftime("%H:%M")
    parts = []
    if auto:
        parts.append(f"\U0001f527 Tradebot fixed a problem by itself ({stamp}):\n" + "\n".join(f"- {m}" for m in auto))
    if new:
        parts.append(f"⚠️ Tradebot problem ({stamp}):\n" + "\n".join(f"- {m}" for m in new))
    if still:
        parts.append(f"⚠️ Tradebot, still not fixed ({stamp}):\n" + "\n".join(f"- {m}" for m in still))
    if fixed:
        parts.append(f"✅ Tradebot, fixed ({stamp}):\n" + "\n".join(f"- {m}" for m in fixed))
    return "\n\n".join(parts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, choices=["intraday", "analysis"])
    ap.add_argument("--file", required=True, help="the run's output")
    ap.add_argument("--dry-run", action="store_true", help="print the message instead of sending it")
    ap.add_argument("--any-time", action="store_true", help="don't limit to market hours (testing)")
    ap.add_argument("--state", help="state file to use instead of alerts_state.json (testing)")
    args = ap.parse_args()

    global STATE
    if args.state:
        STATE = Path(args.state)
    now = dt.datetime.now(dt.timezone.utc)
    if not args.any_time and not market_session(now):
        return 0
    try:
        text = Path(args.file).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        text = ""
    if args.run == "intraday":
        found = find_problems(text)
        found.update(watchlist_age_problem(now))
    else:
        found = analysis_problems(text, now.astimezone(NY).date())

    state = load_state()
    new, still, fixed = update(state, args.run, found, now)
    auto = [l.strip().split(": ", 1)[1] for l in text.splitlines()
            if l.strip().startswith(("AUTO-FIXED:", "STOPPED:"))]
    message = compose(new, still, fixed, now, auto)
    if message:
        if args.dry_run:
            print(message)
        else:
            from daily_report import telegram_send
            try:
                telegram_send(message)
                print("Alert sent to Telegram:\n" + message)
            except RuntimeError as e:
                print(f"Alert NOT sent ({e}):\n{message}")
                # send again on the next run
                for p in state.get(args.run, {}).values():
                    if p.get("sent") == now.isoformat(timespec="seconds"):
                        p.pop("sent")
                for m in fixed:
                    state[args.run][f"unsent-fix:{m[:60]}"] = {"since": now.isoformat(), "streak": 0,
                                                              "message": m, "sent": now.isoformat()}
    if not args.dry_run or args.state:
        save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
