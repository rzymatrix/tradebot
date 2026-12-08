"""
backtest.py - replay the intraday bot's rules (strategy_intraday.py) on past 5-minute prices.
Read-only: it downloads prices from Yahoo Finance and never connects to IBKR.

It trades like intraday_momentum.py does:
  - a buy signal on a completed bar places a limit order for the next bar; it fills only if the price
    gets down to the limit in that bar (otherwise it is cancelled, as live)
  - a protective stop is live from the fill; an exit signal sells at the next bar's open
  - no buys in the first N / last 30 minutes, everything sold 10 minutes before the close
  - size = the bot's % of a $100,000 book per trade, total under the bot's exposure ceiling
  - $1 commission per order and 0.02% slippage per side, so rules that trade a lot pay for it

Prices are cached in backtest_data/ and the cache grows every night, so the history gets longer
than Yahoo's 60 days over time.

Usage:
  python backtest.py                      both bots, all cached days, current strategy_intraday.py
  python backtest.py --strategy other.py  the same with another version of the rules
  python backtest.py --start 2026-12-01   only days from this date
  python backtest.py --json out.json      also write the results as JSON
  python backtest.py --trades             list every simulated trade
"""
import argparse
import datetime as dt
import importlib.util
import json
import math
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
DATA = HERE / "backtest_data"
NY = ZoneInfo("America/New_York")
CAPITAL = 100_000.0
COMMISSION = 1.0          # $ per order
SLIPPAGE = 0.0002         # per side
CEILING = {"main": 50.0, "risky": 30.0}   # % of the book in intraday positions (typical live values)


HOLDOUT_DAYS = 15         # newest trading days kept out of the tuning (improve_gate.py)


def universe():
    import intraday_momentum as im
    return list(im.DEFAULTS["intraday_universe"])


def bot_cfg(name):
    import bots
    import intraday_momentum as im
    cfg = dict(im.DEFAULTS)
    cfg.update(bots.BOTS[name]["intraday_overrides"])
    return cfg


def load_strategy(path=None):
    path = Path(path) if path else HERE / "strategy_intraday.py"
    spec = importlib.util.spec_from_file_location(f"strategy_{abs(hash(str(path)))}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- data
def update_cache(symbols, quiet=False):
    """Download the last 60 days of 5-minute bars and merge them into backtest_data/<SYM>.csv."""
    import yfinance as yf
    DATA.mkdir(exist_ok=True)
    df = yf.download(symbols, period="60d", interval="5m", auto_adjust=False, group_by="ticker",
                     progress=False, threads=True, prepost=False)
    for s in symbols:
        try:
            sub = df[s].dropna(subset=["Close"])
        except KeyError:
            continue
        sub = sub[["Open", "High", "Low", "Close", "Volume"]]
        sub.index = sub.index.tz_convert(NY)
        path = DATA / f"{s}.csv"
        if path.exists():
            old = read_cached(s)
            sub = pd.concat([old[~old.index.isin(sub.index)], sub]).sort_index()
        sub.to_csv(path)
    if not quiet:
        print(f"price cache updated: {len(symbols)} symbols")


def read_cached(s):
    df = pd.read_csv(DATA / f"{s}.csv", index_col=0)
    df.index = pd.to_datetime(df.index, utc=True).tz_convert(NY)
    return df


def load_bars(symbols, start=None):
    out = {}
    for s in symbols:
        if not (DATA / f"{s}.csv").exists():
            continue
        df = read_cached(s)
        # only completed regular-session bars of full days
        df = df[(df.index.time >= dt.time(9, 30)) & (df.index.time < dt.time(16, 0))]
        if start:
            # keep 5 earlier days so the indicators are warmed up, as live (it loads 5 days)
            first = pd.Timestamp(start, tz=NY) - pd.Timedelta(days=8)
            df = df[df.index >= first]
        out[s] = df
    return out


# ---------------------------------------------------------------- simulation
def simulate(strategy, bot, bars, start=None):
    cfg = bot_cfg(bot)
    frames = {s: strategy.indicator_frame(b) for s, b in bars.items() if len(b) > 30}
    times = sorted(set().union(*[f.index for f in frames.values()])) if frames else []
    start_d = dt.date.fromisoformat(start) if start else None
    pos, pending, exits, trades = {}, {}, set(), []
    day_pnl = {}

    def close_trade(s, price, when, why):
        p = pos.pop(s)
        px = price * (1 - SLIPPAGE)
        pnl = (px - p["entry"]) * p["qty"] - 2 * COMMISSION
        trades.append({"symbol": s, "day": when.date().isoformat(), "in_time": p["time"],
                       "out_time": when.strftime("%H:%M"), "entry": round(p["entry"], 2),
                       "exit": round(px, 2), "qty": p["qty"], "pnl": round(pnl, 2), "why": why,
                       "bars": p.get("bars", 0)})
        day_pnl[when.date()] = day_pnl.get(when.date(), 0.0) + pnl

    for t in times:
        d = t.date()
        if start_d and d < start_d:
            continue
        bar_end = t + dt.timedelta(minutes=5)
        open_t = t.replace(hour=9, minute=30)
        close_t = t.replace(hour=16, minute=0)

        # 1. orders placed after the previous bar act during this bar
        for s in list(exits):              # exit signal -> market sell at this bar's open
            if s in pos and t in frames[s].index:
                close_trade(s, frames[s].at[t, "open"], t, pos[s]["why_exit"])
            exits.discard(s)
        for s, o in list(pending.items()):   # limit buy lives for this one bar
            pending.pop(s)
            if t not in frames[s].index or o["day"] != d:
                continue
            row = frames[s].loc[t]
            if row["low"] <= o["limit"]:
                fill = min(row["open"], o["limit"]) * (1 + SLIPPAGE)
                pos[s] = {"entry": fill, "qty": o["qty"], "stop": o["stop"], "time": t.strftime("%H:%M")}
        # protective stops
        for s in list(pos):
            if t in frames[s].index:
                row = frames[s].loc[t]
                if row["low"] <= pos[s]["stop"]:
                    close_trade(s, min(row["open"], pos[s]["stop"]), t, "stop")

        # 2. the live run just after this bar completes
        if bar_end >= close_t - dt.timedelta(minutes=cfg["intraday_flatten_last_min"]):
            for s in list(pos):            # flat before the close: sell at the next bar's open
                pos[s]["why_exit"] = "end of day"
                exits.add(s)
            if bar_end >= close_t:         # last bar: sell at its close
                for s in list(pos):
                    close_trade(s, frames[s].at[t, "close"] if t in frames[s].index else pos[s]["entry"], t, "end of day")
                exits.clear()
            pending.clear()
            continue

        for s in list(pos):
            if t not in frames[s].index or s in exits:
                continue
            v = strategy.row_values(frames[s].loc[t], t)
            if v is None:
                continue
            strategy.on_bar(pos[s], v, cfg)
            sell, why = strategy.is_sell(v, pos[s], cfg)
            if sell:
                pos[s]["why_exit"] = why
                exits.add(s)

        if bar_end < open_t + dt.timedelta(minutes=cfg["intraday_no_entry_first_min"]):
            continue
        if bar_end >= close_t - dt.timedelta(minutes=cfg["intraday_no_entry_last_min"]):
            continue
        invested = sum(p["entry"] * p["qty"] for p in pos.values()) + \
            sum(o["limit"] * o["qty"] for o in pending.values())
        budget = CEILING[bot] / 100 * CAPITAL
        for s, f in frames.items():
            if s in pos or s in pending or t not in f.index:
                continue
            v = strategy.row_values(f.loc[t], t)
            if v is None or not strategy.is_buy(v, cfg):
                continue
            price = v["close"]
            lim = min(strategy.entry_limit(v, cfg), round(price * 1.01, 2))
            stop = strategy.stop_price(v, cfg)
            stop = round(min(max(stop, price * 0.95), price * 0.998), 2)     # same clamp as live
            qty = math.floor(min(CAPITAL * cfg["intraday_position_pct"], budget - invested) / price)
            if qty < 1 or stop >= price:
                continue
            pending[s] = {"limit": lim, "stop": stop, "qty": qty, "day": d}
            invested += lim * qty
    return trades, day_pnl


def metrics(trades, day_pnl, days):
    pnl = [t["pnl"] for t in trades]
    wins = [p for p in pnl if p > 0]
    losses = [-p for p in pnl if p <= 0]
    eq, peak, dd = 0.0, 0.0, 0.0
    for d in days:
        eq += day_pnl.get(d, 0.0)
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {
        "days": len(days), "trades": len(pnl), "pnl": round(sum(pnl), 2),
        "win_rate": round(len(wins) / len(pnl) * 100, 1) if pnl else 0.0,
        "avg_trade": round(sum(pnl) / len(pnl), 2) if pnl else 0.0,
        "profit_factor": round(sum(wins) / sum(losses), 2) if losses and sum(losses) > 0 else (99.0 if wins else 0.0),
        "max_drawdown": round(dd, 2),
    }


def run(strategy_path=None, start=None, update=True, quiet=False):
    """{bot: {"all": metrics, "first_half": ..., "second_half": ..., "trades": [...]}}"""
    syms = universe()
    if update:
        try:
            update_cache(syms, quiet=quiet)
        except Exception as e:      # noqa: BLE001 - offline: use the cache
            print(f"(price download failed, using the cache: {e})")
    bars = load_bars(syms, start)
    strategy = load_strategy(strategy_path)
    out = {"strategy": getattr(strategy, "VERSION", "?")}
    for bot in ("main", "risky"):
        trades, day_pnl = simulate(strategy, bot, bars, start)
        days = sorted({t.date() for b in bars.values() for t in b.index
                       if not start or t.date() >= dt.date.fromisoformat(start)})
        half = len(days) // 2

        def part(ds):
            keep = set(ds)
            return metrics([t for t in trades if dt.date.fromisoformat(t["day"]) in keep], day_pnl, list(ds))

        # the newest HOLDOUT_DAYS are kept out of the tuning: improve_gate.py checks a change on
        # them last, and the command line below never shows them
        dev, hold = (days[:-HOLDOUT_DAYS], days[-HOLDOUT_DAYS:]) if len(days) >= 3 * HOLDOUT_DAYS else (days, [])
        dh = len(dev) // 2
        out[bot] = {
            "all": metrics(trades, day_pnl, days),
            "first_half": part(days[:half]),
            "second_half": part(days[half:]),
            "dev": part(dev), "dev_first": part(dev[:dh]), "dev_second": part(dev[dh:]),
            "holdout": part(hold),
            "period": f"{days[0]} to {days[-1]}" if days else "no data",
            "dev_period": f"{dev[0]} to {dev[-1]}" if dev else "no data",
            "holdout_start": str(hold[0]) if hold else None,
            "trades": trades,
            "dev_trades": [t for t in trades if dt.date.fromisoformat(t["day"]) in set(dev)],
        }
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--strategy", help="path of the rules file (default strategy_intraday.py)")
    ap.add_argument("--start", help="first day, YYYY-MM-DD")
    ap.add_argument("--no-update", action="store_true", help="use the cached prices only")
    ap.add_argument("--json", help="write the results here")
    ap.add_argument("--trades", action="store_true", help="list every trade")
    args = ap.parse_args()
    res = run(args.strategy, args.start, update=not args.no_update)
    print(f"Strategy {res['strategy']}")
    print(f"(The newest {HOLDOUT_DAYS} trading days are held out for improve_gate.py's final check "
          "and not shown here.)")
    for bot in ("main", "risky"):
        r = res[bot]
        print(f"\n{bot} ({r['dev_period']}):")
        for part in ("dev", "dev_first", "dev_second"):
            m = r[part]
            print(f"  {part:11s} {m['trades']:4d} trades, P&L {m['pnl']:+10.2f}, win {m['win_rate']:5.1f}%, "
                  f"avg {m['avg_trade']:+7.2f}, profit factor {m['profit_factor']:5.2f}, "
                  f"max drawdown {m['max_drawdown']:8.2f}")
        if args.trades:
            for t in r["dev_trades"]:
                print(f"    {t['day']} {t['symbol']:5s} {t['in_time']}-{t['out_time']} {t['qty']:4d} sh "
                      f"{t['entry']:.2f} -> {t['exit']:.2f} {t['pnl']:+8.2f} ({t['why'][:40]})")
    if args.json:
        for bot in ("main", "risky"):
            for k in ("all", "first_half", "second_half", "holdout", "trades", "holdout_start", "period"):
                res[bot].pop(k, None)
        Path(args.json).write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
