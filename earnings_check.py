"""
earnings_check.py - next earnings date for a few tickers, from Yahoo Finance (no FMP calls).

Usage:  python earnings_check.py AAPL MSFT NVDA [--days 10]
Prints one line per ticker and exits 0. Tickers reporting within --days calendar
days (default 10) are flagged "SOON" - the watchlist builder drops those.
"""
import argparse
import datetime as dt


def next_earnings(sym):
    import yfinance as yf
    t = yf.Ticker(sym.replace(".", "-"))
    try:
        cal = t.calendar or {}
        dates = cal.get("Earnings Date") if isinstance(cal, dict) else None
        if dates:
            return min(d if isinstance(d, dt.date) else d.date() for d in dates)
    except Exception:
        pass
    try:
        df = t.get_earnings_dates(limit=8)
        today = dt.date.today()
        future = sorted(d.date() for d in df.index if d.date() >= today)
        return future[0] if future else None
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("symbols", nargs="+")
    ap.add_argument("--days", type=int, default=10)
    a = ap.parse_args()
    today = dt.date.today()
    for s in a.symbols:
        s = s.upper()
        d = next_earnings(s)
        if d is None:
            print(f"{s}: earnings date UNKNOWN")
        else:
            left = (d - today).days
            flag = "SOON" if 0 <= left <= a.days else "ok"
            print(f"{s}: next earnings {d} ({left} days) {flag}")


if __name__ == "__main__":
    main()
