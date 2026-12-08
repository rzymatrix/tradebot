"""
strategy_intraday.py - the intraday bot's buy and sell rules, in one place.

Used by BOTH:
  intraday_momentum.py   live paper trading, every 5 minutes (the last completed bar)
  backtest.py            replays the same rules bar by bar on past 5-minute prices
so a rule is backtested exactly as it trades.

This is the ONLY file the nightly self-improvement (nightly-improve skill) may change, and only
through improve_gate.py, which backtests a change and keeps it only if it is better on both halves of
the history. Position size, the exposure ceiling, the paper-account checks, order handling and the
"flat before the close" rule live in intraday_momentum.py and are not changed here.

Rules for this file (improve_gate.py checks them):
  - imports: only math, datetime, numpy, pandas
  - no file, network or process access
  - indicator_frame() may only use bars up to each row (no look-ahead)
  - the stop must stay between 0.2% and 5% below the entry price (the live bot clamps it too)

Baseline (07 Dec 2026): buy when a bar closes back above both VWAP and EMA20 on volume >= the bot's
volume multiple; sell when a bar closes below VWAP or EMA20; stop = entry - 1.5 x ATR(14).
auto-2026-12-09: no new entries on signal bars from 12:00 NY, and none closing >0.5% above VWAP
  (afternoon entries and chases made nearly all of the 60-day backtest loss, both halves).
"""
import math

import numpy as np
import pandas as pd

VERSION = "auto-2026-12-09"

# Tunable numbers for the rules below. The bot's own settings (bots.py / config) such as
# intraday_volume_mult and intraday_stop_atr arrive in `cfg`.
PARAMS = {
    "ema_span": 20,
    "atr_len": 14,
    "avg_volume_bars": 20,
    "entry_limit_pct": 0.003,       # buy limit this far above the signal bar's close
    "last_entry_bar": "12:00",      # no new entries on signal bars at or after this NY time
    "max_above_vwap_pct": 0.005,    # skip signals closing more than this far above VWAP (chasing)
}


def indicator_frame(bars):
    """One row per 5-minute bar with everything the rules need, computed only from that bar and
    earlier ones. Rows without enough data are NaN. `bars` has Open/High/Low/Close/Volume and a
    New York time index (several days)."""
    p = PARAMS
    day = bars.index.date
    typical = (bars["High"] + bars["Low"] + bars["Close"]) / 3
    cum_v = bars["Volume"].groupby(day).cumsum()
    vwap = (typical * bars["Volume"]).groupby(day).cumsum() / cum_v.replace(0, np.nan)
    ema = bars["Close"].ewm(span=p["ema_span"], adjust=False).mean()
    prev_close = bars["Close"].shift(1)
    tr = pd.concat([bars["High"] - bars["Low"], (bars["High"] - prev_close).abs(),
                    (bars["Low"] - prev_close).abs()], axis=1).max(axis=1)
    f = pd.DataFrame({
        "open": bars["Open"], "high": bars["High"], "low": bars["Low"],
        "close": bars["Close"], "prev_close": prev_close,
        "vwap": vwap, "prev_vwap": vwap.shift(1),
        "ema": ema, "prev_ema": ema.shift(1),
        "atr": tr.rolling(p["atr_len"]).mean(),
        "volume": bars["Volume"],
        "avg_volume": bars["Volume"].rolling(p["avg_volume_bars"]).mean().shift(1),
    }, index=bars.index)
    # not enough data: the first bars of each day (VWAP needs 3) and the first 24 bars overall
    bar_of_day = pd.Series(1, index=bars.index).groupby(day).cumsum()
    f[(bar_of_day < 3).values] = np.nan
    f.iloc[:24] = np.nan
    return f


def row_values(row, when):
    """A frame row as the dict the rules use, or None if any value is missing."""
    v = {k: float(row[k]) for k in row.index}
    if any(math.isnan(x) for x in v.values()):
        return None
    v["bar_time"] = when.strftime("%H:%M")
    return v


def is_buy(v, cfg):
    above_now = v["close"] > v["vwap"] and v["close"] > v["ema"]
    above_before = v["prev_close"] > v["prev_vwap"] and v["prev_close"] > v["prev_ema"]
    vol_ok = v["avg_volume"] > 0 and v["volume"] >= cfg["intraday_volume_mult"] * v["avg_volume"]
    early = v["bar_time"] < PARAMS["last_entry_bar"]
    not_chasing = v["close"] <= v["vwap"] * (1 + PARAMS["max_above_vwap_pct"])
    return above_now and not above_before and vol_ok and early and not_chasing


def entry_limit(v, cfg):
    return round(v["close"] * (1 + PARAMS["entry_limit_pct"]), 2)


def stop_price(v, cfg):
    return round(v["close"] - cfg["intraday_stop_atr"] * v["atr"], 2)


def on_bar(pos, v, cfg):
    """Called once per new completed bar while a position is open, before is_sell. `pos` is the
    position's saved state (entry, stop, qty, time); it may store extra JSON-friendly values here,
    e.g. a count of bars or the highest close."""
    pos["bars"] = pos.get("bars", 0) + 1


def is_sell(v, pos, cfg):
    """(sell?, reason)"""
    if v["close"] < v["vwap"] or v["close"] < v["ema"]:
        return True, f"5m close {v['close']:.2f} below VWAP {v['vwap']:.2f} or EMA20 {v['ema']:.2f}"
    return False, ""
