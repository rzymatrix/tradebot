"""
yf_shim.py - run a tradermonty skill script with Yahoo Finance prices instead of
FMP (the free FMP plan blocks ETFs like SPY/QQQ, quotes and batch history).

Replaced on FMPClient (only if the skill's client has them):
  get_historical_prices, get_quote, get_batch_quotes
Everything else in the skill runs unchanged.

Usage:
  python yf_shim.py <path/to/skill_script.py> [script args...]
"""
import math
import runpy
import sys
from pathlib import Path

_HIST = {}          # symbol -> list of bars, most recent first (FMP order)


def _bars_from_df(df):
    rows = []
    for ts, r in df.iterrows():
        vals = [r.get("Open"), r.get("High"), r.get("Low"), r.get("Close"), r.get("Volume")]
        if any(v is None or (isinstance(v, float) and math.isnan(v)) for v in vals):
            continue
        rows.append({
            "date": ts.strftime("%Y-%m-%d"),
            "open": float(r["Open"]), "high": float(r["High"]),
            "low": float(r["Low"]), "close": float(r["Close"]),
            "adjClose": float(r.get("Adj Close", r["Close"])), "volume": int(r["Volume"]),
        })
    rows.reverse()
    return rows


def _yahoo_symbol(sym):
    return sym.replace(".", "-")            # BRK.B -> BRK-B


def _load(symbols):
    """Download 2y of daily bars for any symbols not cached yet (one batch call)."""
    import yfinance as yf
    todo = [s for s in dict.fromkeys(symbols) if s not in _HIST]
    for i in range(0, len(todo), 200):
        chunk = todo[i:i + 200]
        ymap = {_yahoo_symbol(s): s for s in chunk}
        df = yf.download(list(ymap), period="2y", interval="1d", auto_adjust=False,
                         group_by="ticker", progress=False, threads=True)
        for ysym, sym in ymap.items():
            try:
                sub = df[ysym] if len(ymap) > 1 or ysym in df.columns.get_level_values(0) else df
                _HIST[sym] = _bars_from_df(sub.dropna(how="all"))
            except Exception:
                _HIST[sym] = []


def _history(symbol, days):
    _load([symbol])
    bars = _HIST.get(symbol) or []
    return {"symbol": symbol, "historical": bars[:days]} if bars else None


def _quote(symbol):
    bars = _HIST.get(symbol) or []
    if len(bars) < 2:
        return None
    year = bars[:252]
    return {
        "symbol": symbol,
        "date": bars[0]["date"],
        "price": bars[0]["close"],
        "previousClose": bars[1]["close"],
        "change": bars[0]["close"] - bars[1]["close"],
        "changesPercentage": (bars[0]["close"] / bars[1]["close"] - 1) * 100,
        "yearHigh": max(b["high"] for b in year),
        "yearLow": min(b["low"] for b in year),
        "volume": bars[0]["volume"],
        "avgVolume": int(sum(b["volume"] for b in bars[:50]) / min(50, len(bars))),
        "priceAvg50": sum(b["close"] for b in bars[:50]) / min(50, len(bars)),
        "priceAvg200": sum(b["close"] for b in bars[:200]) / min(200, len(bars)),
    }


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    script = Path(sys.argv[1]).resolve()
    sys.path.insert(0, str(script.parent))
    import fmp_client
    cls = fmp_client.FMPClient

    def get_historical_prices(self, symbol, days=365):
        return _history(symbol, days)

    def get_quote(self, symbols):
        syms = [s.strip().upper() for s in str(symbols).split(",") if s.strip()]
        _load(syms)
        out = [q for q in (_quote(s) for s in syms) if q]
        return out or None

    def get_batch_quotes(self, symbols):
        syms = [s.strip().upper() for s in symbols]
        _load(syms)
        return {s: q for s in syms if (q := _quote(s))}

    for name, fn in (("get_historical_prices", get_historical_prices),
                     ("get_quote", get_quote), ("get_batch_quotes", get_batch_quotes)):
        if hasattr(cls, name):
            setattr(cls, name, fn)

    sys.argv = [str(script)] + sys.argv[2:]
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()
