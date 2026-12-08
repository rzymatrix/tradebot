"""signal_pnl.py - read-only: the intraday trades' P&L at the prices the bot actually saw.

IBKR's paper account fills with 15-minute-delayed prices (no real-time data subscription), so the
paper P&L of the 5-minute intraday trades is distorted. This prices every intraday round trip the
way a real-time account would have filled it:
  - buy:  the close of the 5-minute bar that gave the signal (from the BUY line in the intraday log)
  - sell on an exit signal: the 5-minute close the bot sold on (from the SELL line)
  - sell at the end of the day: the last finished Yahoo 5-minute bar at that moment
  - protective stop filled: the stop price
Costs are left out on both sides (the paper account charges none).

Usage: python signal_pnl.py [YYYY-MM-DD]     (default: today)
       python signal_pnl.py --record [DAY]  add the day's result to intraday_real.csv (23:10 report)
Used by daily_report.py and trade_postmortem.py.
"""

import csv
import datetime as dt
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

DIR = Path(__file__).resolve().parent
NY = ZoneInfo("America/New_York")
LOCAL = dt.datetime.now().astimezone().tzinfo          # the log writes local (Kyiv) time

HEADER = re.compile(r"^===== .*intraday_momentum\.py --bot (\w+)")
LINE = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] ([A-Z.\-]+): (.*)$")
BUY = re.compile(r"^BUY ([\d.]+) limit ([\d.]+), stop ([\d.]+) - 5m bar \S+ closed ([\d.]+)")
SELL = re.compile(r"^SELL ([\d.]+) at market - (.*)$")
CLOSE = re.compile(r"5m close ([\d.]+)")


def log_events(day):
    """BUY and SELL lines of the intraday log for `day`, with the bot whose run wrote them."""
    path = DIR / "logs" / f"intraday-{day}.log"
    events, bot = [], None
    if not path.exists():
        return events
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        h = HEADER.match(raw.lstrip("\ufeff"))
        if h:
            bot = h.group(1)
            continue
        if raw.startswith("====="):
            bot = None                      # another script's section
            continue
        m = LINE.match(raw)
        if not m or not bot:
            continue
        when = dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=LOCAL)
        sym, text = m.group(2), m.group(3)
        b = BUY.match(text)
        if b:
            events.append({"time": when, "bot": bot, "sym": sym, "side": "BUY",
                           "limit": float(b.group(2)), "stop": float(b.group(3)),
                           "price": float(b.group(4))})
            continue
        s = SELL.match(text)
        if s:
            c = CLOSE.search(s.group(2))
            events.append({"time": when, "bot": bot, "sym": sym, "side": "SELL",
                           "price": float(c.group(1)) if c else None, "why": s.group(2)})
    return events


def ledger_orders(day, bot=None):
    """The day's intraday fills from fills_ledger.csv, part-fills of one order merged."""
    path = DIR / "fills_ledger.csv"
    if not path.exists():
        return []
    rows = []
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["strategy"] != "intraday" or (bot and r["bot"] != bot):
                continue
            t = dt.datetime.fromisoformat(r["time"])
            if t.astimezone(NY).date().isoformat() != day:
                continue
            rows.append({"time": t.astimezone(LOCAL), "bot": r["bot"], "sym": r["symbol"],
                         "side": r["side"], "qty": float(r["shares"]), "price": float(r["price"]),
                         "ref": r["order_ref"]})
    rows.sort(key=lambda r: r["time"])
    orders = []
    for r in rows:
        o = orders[-1] if orders else None
        if (o and o["bot"] == r["bot"] and o["sym"] == r["sym"] and o["side"] == r["side"]
                and o["ref"] == r["ref"] and (r["time"] - o["time"]).total_seconds() < 120):
            o["price"] = (o["price"] * o["qty"] + r["price"] * r["qty"]) / (o["qty"] + r["qty"])
            o["qty"] += r["qty"]
        else:
            orders.append(dict(r))
    return orders


def yahoo_close(sym, when):
    """Close of the last finished Yahoo 5-minute bar at `when` (None if not available)."""
    try:
        import yfinance as yf
        df = yf.Ticker(sym).history(period="5d", interval="5m")
        if df.empty:
            return None
        df.index = df.index.tz_convert(NY)
        done = df[df.index + dt.timedelta(minutes=5) <= when.astimezone(NY)]
        return float(done["Close"].iloc[-1]) if len(done) else None
    except Exception:
        return None


def round_trips(day, bot=None):
    """Closed intraday round trips: fill P&L vs P&L at the prices the bot saw."""
    events = log_events(day)
    open_, trips = {}, []
    for o in ledger_orders(day, bot):
        key = (o["bot"], o["sym"])
        near = [e for e in events if e["bot"] == o["bot"] and e["sym"] == o["sym"]
                and e["side"] == o["side"] and e["time"] <= o["time"] + dt.timedelta(seconds=60)]
        ev = near[-1] if near else None
        if o["side"] == "BUY":
            pos = open_.setdefault(key, {"qty": 0.0, "cost": 0.0, "sig_cost": 0.0, "stop": None,
                                         "time": o["time"], "since": o["time"], "exact": True})
            sig = ev["price"] if ev else o["price"]
            pos["exact"] &= ev is not None
            pos["qty"] += o["qty"]
            pos["cost"] += o["qty"] * o["price"]
            pos["sig_cost"] += o["qty"] * sig
            pos["stop"] = ev["stop"] if ev else pos["stop"]
            continue
        pos = open_.get(key)
        if not pos:
            continue                         # sell of a position bought on an earlier day
        if o["ref"].endswith("-stop") and pos["stop"]:
            sig, how = pos["stop"], "stop"
        elif ev and ev["time"] >= pos["since"] - dt.timedelta(seconds=60):
            sig, how = ev["price"], "signal"
            if sig is None:
                sig, how = yahoo_close(o["sym"], ev["time"]), "end of day"
        else:
            sig, how = None, "?"
        exact = pos["exact"] and sig is not None
        if sig is None:
            sig = o["price"]                 # unknown: use the fill, so it adds no difference
        qty = min(o["qty"], pos["qty"])
        avg, sig_avg = pos["cost"] / pos["qty"], pos["sig_cost"] / pos["qty"]
        trips.append({"bot": o["bot"], "sym": o["sym"], "qty": qty, "entry": avg, "exit": o["price"],
                      "sig_entry": sig_avg, "sig_exit": sig, "exit_type": how, "exact": exact,
                      "pnl": qty * (o["price"] - avg), "sig_pnl": qty * (sig - sig_avg),
                      "opened": pos["time"], "closed": o["time"]})
        pos["qty"] -= qty
        pos["cost"] -= qty * avg
        pos["sig_cost"] -= qty * sig_avg
        if pos["qty"] <= 1e-9:
            del open_[key]
    return trips


def summary(trips):
    """One-line summary dict for a list of round trips."""
    return {"trades": len(trips), "pnl": sum(t["pnl"] for t in trips),
            "sig_pnl": sum(t["sig_pnl"] for t in trips),
            "wins": sum(t["pnl"] > 0 for t in trips), "losses": sum(t["pnl"] < 0 for t in trips),
            "sig_wins": sum(t["sig_pnl"] > 0 for t in trips),
            "sig_losses": sum(t["sig_pnl"] < 0 for t in trips),
            "inexact": sum(not t["exact"] for t in trips)}


def report_line(trips):
    """The line daily_report.py prints under a bot (None if it made no intraday round trips)."""
    if not trips:
        return None
    s = summary(trips)
    usd = lambda x: f"{'-' if x < 0 else '+'}${abs(x):,.2f}"
    line = (f"  Intraday at the prices the bot saw: {usd(s['sig_pnl'])} ({s['sig_wins']} wins, "
            f"{s['sig_losses']} losses) vs {usd(s['pnl'])} on paper fills "
            f"(IBKR paper fills use 15-minute-old prices)")
    if s["inexact"]:
        line += f"; {s['inexact']} trade(s) without a logged signal price counted at the fill"
    return line


def record(day):
    """Add the day's intraday result per bot to intraday_real.csv (once per day; trading days only).
    bots.intraday_size_factor() reads it to end the half-size probation."""
    import pandas_market_calendars as mcal
    import bots
    if mcal.get_calendar("NYSE").schedule(day, day).empty:
        print(f"{day}: market closed, nothing recorded")
        return
    path = DIR / "intraday_real.csv"
    cols = ["date", "bot", "trades", "sig_pnl", "fill_pnl"]
    rows = []
    if path.exists():
        with open(path, newline="", encoding="utf-8") as f:
            rows = [r for r in csv.DictReader(f) if r["date"] != day]
    trips = round_trips(day)
    for bot, cfg in bots.BOTS.items():
        if "watchlist" not in cfg:
            continue                    # bots without intraday trading
        s = summary([t for t in trips if t["bot"] == bot])
        rows.append({"date": day, "bot": bot, "trades": s["trades"],
                     "sig_pnl": f"{s['sig_pnl']:.2f}", "fill_pnl": f"{s['pnl']:.2f}"})
        print(f"{day} {bot}: {s['trades']} intraday trades, {s['sig_pnl']:+.2f} at the prices seen")
    rows.sort(key=lambda r: (r["date"], r["bot"]))
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--record":
        record(sys.argv[2] if len(sys.argv) > 2 else dt.datetime.now(NY).date().isoformat())
        return
    day = sys.argv[1] if len(sys.argv) > 1 else dt.datetime.now(NY).date().isoformat()
    trips = round_trips(day)
    if not trips:
        print(f"No closed intraday trades on {day}.")
        return
    print(f"Intraday trades {day}: paper fill vs the prices the bot saw (5-minute signal closes)")
    print(f"{'bot':6} {'sym':6} {'qty':>5} {'fill in':>9} {'fill out':>9} {'P&L':>9} "
          f"{'seen in':>9} {'seen out':>9} {'P&L seen':>9}  exit")
    for t in trips:
        print(f"{t['bot']:6} {t['sym']:6} {t['qty']:>5g} {t['entry']:>9.2f} {t['exit']:>9.2f} "
              f"{t['pnl']:>+9.2f} {t['sig_entry']:>9.2f} {t['sig_exit']:>9.2f} {t['sig_pnl']:>+9.2f}"
              f"  {t['exit_type']}{'' if t['exact'] else ' (no signal price, fill used)'}")
    for bot in sorted({t["bot"] for t in trips}):
        s = summary([t for t in trips if t["bot"] == bot])
        print(f"{bot}: {s['trades']} trades, paper fills {s['pnl']:+.2f} ({s['wins']}W/{s['losses']}L), "
              f"at the prices seen {s['sig_pnl']:+.2f} ({s['sig_wins']}W/{s['sig_losses']}L)")


if __name__ == "__main__":
    main()
