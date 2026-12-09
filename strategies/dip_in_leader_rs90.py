"""Dip in a leader, stricter: the same rule as dip_in_leader, but only RS top 10% (not 30%).

A virtual tournament variant, added at the user's request on 09 Dec 2026 to test the study's
suggestion before it replaces the live rule (lessons/research/2026-12-09-dip-shape-and-rs-cut.md:
RS >= 90 dips beat RS 70-90 dips in every period 2005-2024 and in Sep 2025-Nov 2026).
It replaces dip_in_leader in the risky book only if the user changes bots.py.

The original rule:

From the study sessions of 08 Dec 2026 (lessons/research/2026-12-08-dip-in-leader-design.md):
S&P 500 stocks down 8-12% over 5 trading days, still above their 200-day average and in the top
30% by 3-month relative strength. 2015-2024: about +1.6% vs the average stock per trade over 20
days, 55% winners, positive in 2015-19, 2020-24 and 2025-26. Buy at the signal day's close, hold
20 trading days, stop on a daily close 3x the 20-day ATR below the entry.

Strategy file format (checked by tournament.py): imports only math, datetime, numpy, pandas; no
file, network or broker access. META describes the trade; signals() picks today's buys.
"""
import numpy as np
import pandas as pd

META = {
    "name": "dip_in_leader_rs90",
    "description": "strong stock (RS top 10%, above 200dma) down 8-12% in 5 days; hold 20 days",
    "added": "2026-12-09",
    "source": "lessons/research/2026-12-09-dip-shape-and-rs-cut.md",
    "hold_days": 20,          # sell at the close after this many trading days
    "stop_atr": 3.0,          # sell at the close if it closes this many ATR(20) below the entry
    "max_positions": 10,
    "backtest": {"period": "2005-2024", "note": "RS>=90 dips +1.3 to +2.1% vs the average stock per trade in all four 5-year periods"},
}


def signals(px, universe):
    """Today's buy signals. px: {"Open","High","Low","Close","Volume"} DataFrames (dates x symbols)
    whose last row is today (prices near the close). Returns [(symbol, score, reason)], best first."""
    close = px["Close"][[s for s in universe if s in px["Close"].columns]]
    if len(close) < 210:
        return []
    last = close.iloc[-1]
    drop5 = last / close.iloc[-6] - 1
    ma200 = close.iloc[-200:].mean()
    rs63 = last / close.iloc[-64] - 1
    rs_pct = rs63.rank(pct=True)
    ok = (drop5 <= -0.08) & (drop5 >= -0.12) & (last > ma200) & (rs_pct >= 0.90)
    out = []
    for sym in ok[ok.fillna(False)].index:
        out.append((sym, float(rs_pct[sym]),
                    f"down {drop5[sym]:.1%} in 5 days, RS top {1 - rs_pct[sym]:.0%}, above 200dma"))
    out.sort(key=lambda t: -t[1])
    return out
