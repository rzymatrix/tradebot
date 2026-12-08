"""market_switch.py - the one market on/off switch: is SPY above its 200-day average?

From the study sessions (22 years of SPY, lessons/research/2026-12-08-regime-switch-20y.md): every
"go to cash" signal cost return, except "SPY below its 200-day average", which roughly halved the
worst drawdowns. Strong stocks bought below it lagged; dips in leaders still worked, about half as
well. So:
  SPY above its 200dma: full size, idle cash parked in an index fund (parking.py)
  SPY below:            half size for new swing positions, idle cash in Treasury bills (SGOV)

Used by trader_ibkr.py (main's swing buys), tournament.py (strategy sizes) and parking.py.
The answer is cached for 30 minutes in market_switch.json.

    python market_switch.py      prints today's answer
"""
import datetime as dt
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = HERE / "market_switch.json"
BELOW_FACTOR = 0.5           # size of new swing positions while SPY is below its 200dma


def spy_switch(max_age_min=30):
    """{"above": bool, "spy": price, "ma200": value, "factor": 1.0 or 0.5, "time": iso}.
    If prices can't be loaded: the last known answer, else "below" (the careful side)."""
    old = None
    if CACHE.exists():
        try:
            old = json.loads(CACHE.read_text(encoding="utf-8"))
            age = dt.datetime.now() - dt.datetime.fromisoformat(old["time"])
            if age.total_seconds() < max_age_min * 60:
                return old
        except (ValueError, KeyError):
            old = None
    try:
        import yfinance as yf
        close = yf.Ticker("SPY").history(period="2y", interval="1d")["Close"].dropna()
        if len(close) < 200:
            raise RuntimeError(f"only {len(close)} days of SPY prices")
        spy, ma = float(close.iloc[-1]), float(close.iloc[-200:].mean())
        out = {"above": spy > ma, "spy": round(spy, 2), "ma200": round(ma, 2),
               "factor": 1.0 if spy > ma else BELOW_FACTOR, "time": dt.datetime.now().isoformat(timespec="seconds")}
        tmp = CACHE.with_suffix(".tmp")
        tmp.write_text(json.dumps(out), encoding="utf-8")
        tmp.replace(CACHE)
        return out
    except Exception as e:      # noqa: BLE001
        if old:
            return dict(old, stale=str(e))
        return {"above": False, "spy": None, "ma200": None, "factor": BELOW_FACTOR,
                "time": dt.datetime.now().isoformat(timespec="seconds"), "stale": str(e)}


def describe(s=None):
    s = s or spy_switch()
    if s.get("spy") is None:
        return f"SPY vs 200-day average unknown ({s.get('stale')}); treated as below: half size, idle cash in Treasury bills"
    side = "above" if s["above"] else "below"
    rule = "full size, idle cash in the index fund (RSP)" if s["above"] else "half size for new swing buys, idle cash in Treasury bills (SGOV)"
    return f"SPY {s['spy']:.2f} is {side} its 200-day average {s['ma200']:.2f}: {rule}"


if __name__ == "__main__":
    print(describe(spy_switch(max_age_min=0)))
    sys.exit(0)
