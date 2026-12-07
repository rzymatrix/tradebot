"""
research_lib.py - helpers for the study hour's research scripts (research/*.py). Read-only data access
plus one way to save results, so research scripts never need to open or write files themselves.

    import research_lib as rl
    px = rl.load_daily()            # {"Open","High","Low","Close","Volume"}: date x symbol, 2 years,
                                    # S&P 500 + SPY + ^VIX + sector ETFs (refreshed nightly)
    rl.sp500()                      # DataFrame: symbol, name, sector, cik
    rl.regime()                     # market conditions per day (trend, breadth, VIX, sectors)
    rl.setups_scorecard()           # last night's setup scorecard
    rl.movers()                     # every night's top gainers/losers with their features
    rl.insider_buys()               # insider open-market purchases (SEC Form 4)
    rl.trade_journal()              # the bots' own trades, with verdicts
    rl.intraday_bars("AAPL")        # cached 5-minute bars (backtest_data/)
    rl.save("name", text_or_df)     # write research/out/<date>-name.md or .csv
"""
import csv
import datetime as dt
import io
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
MARKET = HERE / "lessons" / "market"
OUTDIR = HERE / "research" / "out"


def load_daily():
    return pd.read_pickle(MARKET / "daily_prices.pkl")


def sp500():
    rows = csv.DictReader(io.StringIO((MARKET / "sp500.csv").read_text(encoding="utf-8")))
    return pd.DataFrame([{"symbol": r["Symbol"].replace(".", "-"), "name": r["Security"],
                          "sector": r["GICS Sector"], "cik": r.get("CIK")} for r in rows])


def regime():
    return pd.read_csv(MARKET / "regime.csv", index_col=0, parse_dates=True)


def setups_scorecard():
    return pd.read_csv(MARKET / "setups.csv")


def movers():
    p = MARKET / "movers.csv"
    return pd.read_csv(p) if p.exists() else pd.DataFrame()


def insider_buys():
    p = MARKET / "insider_buys.csv"
    return pd.read_csv(p) if p.exists() else pd.DataFrame()


def trade_journal():
    p = HERE / "lessons" / "trade_journal.csv"
    return pd.read_csv(p) if p.exists() else pd.DataFrame()


def intraday_bars(symbol):
    import backtest
    return backtest.read_cached(symbol)


def save(name, content):
    """Save a result under research/out/ (the only place research scripts write)."""
    OUTDIR.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch for ch in str(name) if ch.isalnum() or ch in "-_")[:60] or "result"
    stem = OUTDIR / f"{dt.date.today().isoformat()}-{safe}"
    if isinstance(content, pd.DataFrame):
        path = stem.with_suffix(".csv")
        content.to_csv(path)
    else:
        path = stem.with_suffix(".md")
        path.write_text(str(content), encoding="utf-8")
    print(f"saved {path.relative_to(HERE)}")
    return path
