"""
trade_postmortem.py - what happened around each trade of one day, for the nightly review. Read-only:
it reads fills_ledger.csv and the watchlists and downloads 5-minute prices from Yahoo Finance.
It never connects to IBKR.

For every round trip (a buy and its sell) and every position still open it prints:
  - entry, exit, P&L, minutes held
  - best and worst point while the trade was open (how far it went for / against us)
  - what the stock did AFTER the exit until the close (did the exit save money or cut a winner?)
For every watchlist candidate that wasn't bought: did it reach its entry price, and where it closed.

Usage:  python trade_postmortem.py [YYYY-MM-DD]      (default: today in New York)
"""
import csv
import datetime as dt
import json
import sys
from collections import defaultdict, deque
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
NY = ZoneInfo("America/New_York")
KYIV = ZoneInfo("Europe/Kyiv")


def load_fills(day):
    rows = []
    with open(HERE / "fills_ledger.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            t = dt.datetime.fromisoformat(r["time"])
            if t.astimezone(NY).date() == day and r["strategy"] != "park":   # index-fund parking isn't a trade
                r["t"] = t
                r["shares"] = float(r["shares"])
                r["price"] = float(r["price"])
                rows.append(r)
    return sorted(rows, key=lambda r: r["t"])


def round_trips(fills):
    """Pair each sell with earlier buys (first in, first out) per bot and symbol."""
    open_lots = defaultdict(deque)
    trips = []
    for r in fills:
        key = (r["bot"], r["symbol"])
        if r["side"] == "BUY":
            open_lots[key].append(dict(r))
            continue
        left = r["shares"]
        while left > 0 and open_lots[key]:
            lot = open_lots[key][0]
            q = min(left, lot["shares"])
            trips.append({"bot": r["bot"], "strategy": lot["strategy"], "symbol": r["symbol"], "shares": q,
                          "entry_t": lot["t"], "entry": lot["price"], "exit_t": r["t"], "exit": r["price"]})
            lot["shares"] -= q
            left -= q
            if lot["shares"] <= 1e-9:
                open_lots[key].popleft()
    still_open = [lot for lots in open_lots.values() for lot in lots]
    return trips, still_open


def bars_for(symbols, day):
    import yfinance as yf
    out = {}
    for s in sorted(symbols):
        try:
            df = yf.Ticker(s).history(start=day, end=day + dt.timedelta(days=1), interval="5m")
        except Exception as e:      # noqa: BLE001 - a missing symbol shouldn't stop the rest
            print(f"(no prices for {s}: {e})")
            continue
        if not df.empty:
            df.index = df.index.tz_convert(NY)
            out[s] = df
    return out


def pct(a, b):
    return (a / b - 1) * 100


def window(df, start, end=None):
    w = df[df.index >= start.astimezone(NY) - dt.timedelta(minutes=5)]
    return w if end is None else w[w.index < end.astimezone(NY)]


def kyiv(t):
    return t.astimezone(KYIV).strftime("%H:%M")


def main():
    day = dt.date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else dt.datetime.now(NY).date()
    fills = load_fills(day)
    trips, still_open = round_trips(fills)

    watch = {}
    for bot, name in (("main", "watchlist.json"), ("risky", "watchlist_risky.json")):
        try:
            w = json.loads((HERE / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if w.get("date") == day.isoformat():
            watch[bot] = w
    bought = {(r["bot"], r["symbol"]) for r in fills if r["side"] == "BUY"}
    missed = [(bot, c) for bot, w in watch.items() for c in w.get("candidates", [])
              if (bot, c["symbol"]) not in bought]

    symbols = {t["symbol"] for t in trips} | {l["symbol"] for l in still_open} | {c["symbol"] for _, c in missed}
    bars = bars_for(symbols, day)
    print(f"Post-mortem for {day} (times in Kyiv; prices from Yahoo 5-minute bars)\n")

    print(f"== Closed trades ({len(trips)}) ==")
    for t in trips:
        pnl = (t["exit"] - t["entry"]) * t["shares"]
        mins = (t["exit_t"] - t["entry_t"]).total_seconds() / 60
        line = (f"{t['bot']}/{t['strategy']} {t['symbol']}: {t['shares']:g} sh, in {t['entry']:.2f} at "
                f"{kyiv(t['entry_t'])}, out {t['exit']:.2f} at {kyiv(t['exit_t'])} ({mins:.0f} min), "
                f"P&L {pnl:+.2f} ({pct(t['exit'], t['entry']):+.2f}%)")
        df = bars.get(t["symbol"])
        if df is not None:
            held = window(df, t["entry_t"], t["exit_t"])
            after = window(df, t["exit_t"])
            if not held.empty:
                line += (f"\n    while held: best {pct(held['High'].max(), t['entry']):+.2f}%, "
                         f"worst {pct(held['Low'].min(), t['entry']):+.2f}%")
            if not after.empty:
                close = after["Close"].iloc[-1]
                line += (f"\n    after the exit: high {after['High'].max():.2f}, low {after['Low'].min():.2f}, "
                         f"close {close:.2f} ({pct(close, t['exit']):+.2f}% vs exit; holding to the close "
                         f"would have made {(close - t['entry']) * t['shares']:+.2f})")
        print(line)

    # IBKR paper fills use 15-minute-old prices; this is what the intraday trades made at the
    # prices the bot actually acted on (the honest number for judging the intraday rules)
    print("\n== Intraday trades at the prices the bot saw ==")
    try:
        import signal_pnl
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            sys.argv = [sys.argv[0], day.isoformat()]
            signal_pnl.main()
        print(buf.getvalue().rstrip())
    except Exception as e:
        print(f"not available: {e}")

    print(f"\n== Still open ({len(still_open)}) ==")
    for l in still_open:
        line = f"{l['bot']}/{l['strategy']} {l['symbol']}: {l['shares']:g} sh in at {l['price']:.2f} ({kyiv(l['t'])})"
        df = bars.get(l["symbol"])
        if df is not None:
            held = window(df, l["t"])
            if not held.empty:
                line += (f", close {held['Close'].iloc[-1]:.2f} ({pct(held['Close'].iloc[-1], l['price']):+.2f}%), "
                         f"best {pct(held['High'].max(), l['price']):+.2f}%, worst {pct(held['Low'].min(), l['price']):+.2f}%")
        print(line)

    print(f"\n== Watchlist candidates not bought ({len(missed)}; from the day's last watchlists) ==")
    for bot, c in missed:
        line = f"{bot} {c['symbol']} ({c.get('setup', '?')}): entry {c['entry']}, stop {c['stop']}, target {c['target']}"
        df = bars.get(c["symbol"])
        if df is not None and not df.empty:
            hi, lo, close = df["High"].max(), df["Low"].min(), df["Close"].iloc[-1]
            hit = "reached the entry" if hi >= c["entry"] else f"never reached the entry (high {hi:.2f})"
            line += f"\n    today: {hit}, low {lo:.2f}, close {close:.2f} ({pct(close, c['entry']):+.2f}% vs entry)"
            if lo <= c["stop"]:
                line += ", went below its stop"
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
