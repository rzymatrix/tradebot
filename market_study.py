"""
market_study.py - learn from the whole market, not just the bots' own trades. Read-only: it downloads
daily prices from Yahoo Finance and never connects to IBKR. Run nightly by run_review.ps1; the
daily-review skill turns its findings into lessons and learned skills.

1. Today's biggest movers in the S&P 500 (~500 stocks): what they looked like BEFORE they moved
   (near a 52-week high? tight? strong vs the market? which sector? volume?), compared with all stocks.
2. Market conditions, every day for 2 years: trend (SPY vs its 50/200-day averages), breadth
   (% of stocks above their 50-day average), new highs vs lows, VIX, the leading sector.
3. Setup scorecard: for common setups (tight base near the high, volume breakout, pullback in an
   uptrend, strong relative strength, oversold in an uptrend, recent insider buying) the average
   return over the next 5 and 10 trading days versus SPY, overall, in the last 60 days, and in each
   kind of market condition - so the analysis knows which setups work in a market like today's.

Writes lessons/market/:
  study-<date>.md   the findings (read by the nightly review)
  regime.csv        market conditions per day
  setups.csv        the scorecard
  movers.csv        the day's top movers with their features (grows every night)

Usage:  python market_study.py [--date YYYY-MM-DD]
"""
import argparse
import csv
import datetime as dt
import io
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
OUT = HERE / "lessons" / "market"
CONSTITUENTS = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
SECTOR_ETFS = {"XLK": "Technology", "XLF": "Financials", "XLV": "Health Care", "XLE": "Energy",
               "XLI": "Industrials", "XLY": "Consumer Discretionary", "XLP": "Consumer Staples",
               "XLU": "Utilities", "XLB": "Materials", "XLRE": "Real Estate", "XLC": "Communication"}


def constituents():
    """[(symbol, name, sector, cik)] of the S&P 500; cached so a failed download still works."""
    import requests
    OUT.mkdir(parents=True, exist_ok=True)
    cache = OUT / "sp500.csv"
    try:
        r = requests.get(CONSTITUENTS, timeout=30)
        r.raise_for_status()
        cache.write_text(r.text, encoding="utf-8")
    except Exception as e:      # noqa: BLE001
        print(f"(S&P 500 list download failed, using the cached one: {e})")
    rows = csv.DictReader(io.StringIO(cache.read_text(encoding="utf-8")))
    return [(r["Symbol"].replace(".", "-"), r["Security"], r["GICS Sector"], r.get("CIK", "")) for r in rows]


def download(symbols):
    import yfinance as yf
    df = yf.download(symbols, period="2y", interval="1d", auto_adjust=True, group_by="column",
                     progress=False, threads=True)
    px = {k: df[k] for k in ("Open", "High", "Low", "Close", "Volume")}
    # drop dates on which most stocks have no price (holiday rows that only an index has), then
    # fill single missing days, so one gap doesn't blank a 50-day average for 50 days
    keep = px["Close"].notna().mean(axis=1) > 0.5
    return {k: v[keep].ffill(limit=3) for k, v in px.items()}


def features(px, stocks):
    """Wide frames (date x symbol) of features as of each day's close."""
    c, h, l, o, v = px["Close"][stocks], px["High"][stocks], px["Low"][stocks], px["Open"][stocks], px["Volume"][stocks]
    spy = px["Close"]["SPY"]
    prev = c.shift(1)
    tr = pd.concat([(h - l), (h - prev).abs(), (l - prev).abs()]).groupby(level=0).max()
    atr_pct = tr / c
    sma20, sma50, sma200 = c.rolling(20).mean(), c.rolling(50).mean(), c.rolling(200).mean()
    f = {
        "ret_1d": c / prev - 1,
        "ret_5d": c / c.shift(5) - 1,
        "gap": o / prev - 1,
        "dist_high": c / h.rolling(252, min_periods=120).max() - 1,
        "above_50": (c > sma50).astype(float).where(sma50.notna()),
        "above_200": (c > sma200).astype(float).where(sma200.notna()),
        "rs_63": (c / c.shift(63) - 1).sub(spy / spy.shift(63) - 1, axis=0),
        "tightness": atr_pct.rolling(10).mean() / atr_pct.rolling(50).mean(),
        "vol_ratio": v / v.rolling(50).mean().shift(1),
        "new_high_20": (c >= h.rolling(20).max().shift(1)).astype(float),
        "below_20_above_50": ((c < sma20) & (c > sma50)).astype(float),
    }
    # forward returns vs SPY (only for evaluating setups; never used as a feature)
    fwd = {k: (c.shift(-k) / c - 1).sub(spy.shift(-k) / spy - 1, axis=0) for k in (5, 10)}
    return f, fwd


def regimes(px, stocks, f):
    spy, c = px["Close"]["SPY"], px["Close"][stocks]
    hi, lo = px["High"][stocks].rolling(252, min_periods=120).max(), px["Low"][stocks].rolling(252, min_periods=120).min()
    r = pd.DataFrame({
        "spy": spy,
        "spy_above_50": spy > spy.rolling(50).mean(),
        "spy_above_200": spy > spy.rolling(200).mean(),
        "spy_ret_20d": spy / spy.shift(20) - 1,
        "breadth_50": f["above_50"].mean(axis=1) * 100,
        "breadth_200": f["above_200"].mean(axis=1) * 100,
        "new_highs": (px["High"][stocks] >= hi).sum(axis=1),
        "new_lows": (px["Low"][stocks] <= lo).sum(axis=1),
    })
    if "^VIX" in px["Close"]:
        r["vix"] = px["Close"]["^VIX"]
    etf = [e for e in SECTOR_ETFS if e in px["Close"]]
    perf = (px["Close"][etf] / px["Close"][etf].shift(20) - 1).dropna(how="all")
    r["lead_sector"] = perf.idxmax(axis=1).map(SECTOR_ETFS).reindex(r.index)
    r["lag_sector"] = perf.idxmin(axis=1).map(SECTOR_ETFS).reindex(r.index)
    r["trend"] = np.where(r.spy_above_50 & r.spy_above_200, "up",
                          np.where(~r.spy_above_50 & ~r.spy_above_200, "down", "mixed"))
    r["breadth"] = pd.cut(r.breadth_50, [-1, 40, 60, 101], labels=["weak", "mid", "strong"]).astype(str)
    if "vix" in r:
        r["fear"] = pd.cut(r.vix, [0, 16, 24, 200], labels=["calm", "normal", "fearful"]).astype(str)
    r = r.iloc[200:]                      # need 200 days for the averages
    return r


def setups(f, insider_mask=None):
    s = {
        "tight base near high": (f["dist_high"] > -0.05) & (f["tightness"] < 0.8) & (f["above_50"] == 1),
        "volume breakout (20-day high, 1.5x volume)": (f["new_high_20"] == 1) & (f["vol_ratio"] > 1.5),
        "pullback in uptrend": (f["below_20_above_50"] == 1) & (f["above_200"] == 1),
        "strong relative strength (top 10%)": f["rs_63"].rank(axis=1, pct=True) > 0.9,
        "oversold in uptrend (-8% in 5 days)": (f["ret_5d"] < -0.08) & (f["above_200"] == 1),
        "big gap up (>4%) on volume": (f["gap"] > 0.04) & (f["vol_ratio"] > 2),
        "weak (below 200-day, bottom 10% strength)": (f["above_200"] == 0) & (f["rs_63"].rank(axis=1, pct=True) < 0.1),
    }
    if insider_mask is not None:
        s["insider buying in last 30 days"] = insider_mask
    return s


def score(mask, fwd, rows):
    """Average 5/10-day return vs SPY of stocks in the setup, on the given days."""
    out = {}
    for k, r in fwd.items():
        m = mask.loc[rows] & r.loc[rows].notna()
        vals = r.loc[rows].where(m).stack().dropna()
        out[f"n_{k}"] = int(len(vals))
        out[f"avg_{k}d"] = round(float(vals.mean()) * 100, 2) if len(vals) else None
        out[f"win_{k}d"] = round(float((vals > 0).mean()) * 100, 1) if len(vals) else None
    return out


def insider_mask(f):
    path = OUT / "insider_buys.csv"
    mask = pd.DataFrame(False, index=f["ret_1d"].index, columns=f["ret_1d"].columns)
    if not path.exists():
        return None
    buys = pd.read_csv(path)
    if buys.empty:
        return None
    for _, b in buys.iterrows():
        if b["symbol"] in mask.columns:
            d = pd.Timestamp(b["filing_date"])
            mask.loc[(mask.index >= d) & (mask.index < d + pd.Timedelta(days=30)), b["symbol"]] = True
    return mask if mask.values.any() else None


def fmt(x, pct=True):
    return "n/a" if x is None or (isinstance(x, float) and np.isnan(x)) else (f"{x:+.2f}%" if pct else f"{x}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="day to study (default: the last trading day in the data)")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    cons = constituents()
    stocks = [s for s, *_ in cons]
    sector = {s: sec for s, _, sec, _ in cons}
    px = download(stocks + ["SPY", "^VIX"] + list(SECTOR_ETFS))
    pd.to_pickle(px, OUT / "daily_prices.pkl")          # for the study hour (research_lib.load_daily)
    stocks = [s for s in stocks if s in px["Close"] and px["Close"][s].notna().sum() > 260]
    f, fwd = features(px, stocks)
    reg = regimes(px, stocks, f)
    day = pd.Timestamp(args.date) if args.date else reg.index[-1]
    if day not in reg.index:
        print(f"No data for {day.date()}.")
        return 1
    reg.round(4).to_csv(OUT / "regime.csv")
    lines = [f"# Market study {day.date()}", "",
             f"S&P 500 stocks with data: {len(stocks)}. Returns 'vs SPY' = the stock's return minus SPY's.", ""]

    # ---- 1. market conditions
    t = reg.loc[day]
    lines += ["## 1. Market conditions today", "",
              f"- Trend: **{t.trend}** (SPY {'above' if t.spy_above_50 else 'below'} its 50-day and "
              f"{'above' if t.spy_above_200 else 'below'} its 200-day average; {t.spy_ret_20d * 100:+.1f}% in 20 days)",
              f"- Breadth: **{t.breadth}** ({t.breadth_50:.0f}% of stocks above their 50-day average, "
              f"{t.breadth_200:.0f}% above the 200-day; 20 days ago {reg.breadth_50.iloc[-21]:.0f}%)",
              f"- New 52-week highs {int(t.new_highs)}, new lows {int(t.new_lows)}",
              (f"- VIX {t.vix:.1f} (**{t.fear}**)" if "vix" in reg else "- VIX n/a"),
              f"- Leading sector (20 days): {t.lead_sector}; weakest: {t.lag_sector}", ""]
    similar = reg[(reg.trend == t.trend) & (reg.breadth == t.breadth)].index
    like = "the same trend and breadth"
    if len(similar) < 30:          # too few to learn from: match on breadth only
        similar, like = reg[reg.breadth == t.breadth].index, "the same breadth (too few with the same trend too)"
    lines += [f"'Days like today' below = days in the last 2 years with {like}: {len(similar)}.", ""]

    # ---- 2. movers
    r1 = f["ret_1d"].loc[day].dropna()
    pos = f["ret_1d"].index.get_loc(day)
    before = {k: v.iloc[pos - 1] for k, v in f.items()}          # the day BEFORE the move
    gainers, losers = r1.nlargest(15), r1.nsmallest(15)
    def trait_rows(syms):
        return {
            "near 52w high (within 5%)": float((before["dist_high"][syms] > -0.05).mean() * 100),
            "tight (volatility contracting)": float((before["tightness"][syms] < 0.8).mean() * 100),
            "above 50-day average": float((before["above_50"][syms] == 1).mean() * 100),
            "above 200-day average": float((before["above_200"][syms] == 1).mean() * 100),
            "top-30% relative strength": float((before["rs_63"].rank(pct=True)[syms] > 0.7).mean() * 100),
            "volume today > 2x average": float((f["vol_ratio"].loc[day][syms] > 2).mean() * 100),
            "gapped up/down > 2% at the open": float((f["gap"].loc[day][syms].abs() > 0.02).mean() * 100),
        }
    top50 = list(r1.nlargest(50).index)
    allt, gt = trait_rows(list(r1.index)), trait_rows(top50)
    lines += ["## 2. Today's biggest movers", "",
              "What the 50 biggest gainers looked like the day before (vs all stocks):", "",
              "| trait | top 50 gainers | all stocks |", "|---|---|---|"]
    lines += [f"| {k} | {gt[k]:.0f}% | {allt[k]:.0f}% |" for k in gt]
    sec_counts = pd.Series([sector.get(s, "?") for s in top50]).value_counts().head(3)
    lines += ["", "Sectors of the top 50 gainers: " + ", ".join(f"{k} {v}" for k, v in sec_counts.items()), ""]
    lines += ["| top gainers | move | gap | volume x | 52w-high dist before | RS rank before | sector |", "|---|---|---|---|---|---|---|"]
    rows_csv = []
    for side, grp in (("gainer", gainers), ("loser", losers)):
        for s, ret in grp.items():
            rec = {"date": day.date().isoformat(), "side": side, "symbol": s, "sector": sector.get(s, "?"),
                   "ret": round(ret * 100, 2), "gap": round(f["gap"].loc[day][s] * 100, 2),
                   "vol_ratio": round(float(f["vol_ratio"].loc[day][s]), 2),
                   "dist_high_before": round(float(before["dist_high"][s]) * 100, 1),
                   "rs_rank_before": round(float(before["rs_63"].rank(pct=True)[s]) * 100),
                   "tight_before": round(float(before["tightness"][s]), 2)}
            rows_csv.append(rec)
            if side == "gainer":
                lines.append(f"| {s} | {rec['ret']:+.1f}% | {rec['gap']:+.1f}% | {rec['vol_ratio']:.1f} | "
                             f"{rec['dist_high_before']:+.1f}% | {rec['rs_rank_before']} | {rec['sector']} |")
    lines += ["", "Top losers: " + ", ".join(f"{s} {r * 100:+.1f}%" for s, r in losers.items()), ""]
    mpath = OUT / "movers.csv"
    old = pd.read_csv(mpath) if mpath.exists() else pd.DataFrame()
    if not old.empty:
        old = old[old["date"] != day.date().isoformat()]
    pd.concat([old, pd.DataFrame(rows_csv)]).to_csv(mpath, index=False)

    # ---- 3. setup scorecard
    imask = insider_mask(f)
    st = setups(f, imask)
    days_all = reg.index[reg.index <= day]
    recent = days_all[-60:]
    rows = []
    lines += ["## 3. Setup scorecard (average return over the next 5 / 10 trading days vs SPY)", "",
              "Overlapping days, so treat small differences as noise. 'n' = stock-days.", "",
              "| setup | today's count | 2 years: 5d / 10d (win%) | last 60 days: 5d / 10d | days like today: 5d / 10d (n) |",
              "|---|---|---|---|---|"]
    for name, mask in st.items():
        a, r60, sim = score(mask, fwd, days_all), score(mask, fwd, recent), score(mask, fwd, similar)
        today_syms = [s for s in mask.columns if bool(mask.loc[day, s])] if day in mask.index else []
        rows.append({"date": day.date().isoformat(), "setup": name, "today": len(today_syms),
                     **{f"all_{k}": v for k, v in a.items()}, **{f"recent_{k}": v for k, v in r60.items()},
                     **{f"similar_{k}": v for k, v in sim.items()}})
        lines.append(f"| {name} | {len(today_syms)} | {fmt(a['avg_5d'])} / {fmt(a['avg_10d'])} ({fmt(a['win_10d'], False)}%) | "
                     f"{fmt(r60['avg_5d'])} / {fmt(r60['avg_10d'])} | {fmt(sim['avg_5d'])} / {fmt(sim['avg_10d'])} ({sim['n_10']}) |")
    pd.DataFrame(rows).to_csv(OUT / "setups.csv", index=False)
    lines += ["", "Read this as: a setup with a positive number in the 'days like today' column has beaten SPY "
              "in markets like today's; a negative one has lagged it."]

    # ---- 4. today's candidates by the setups that work in days like today
    good = [r for r in rows if (r["similar_avg_10d"] or -1) > 0.3 and r["similar_n_10"] >= 200]
    if good:
        lines += ["", "## 4. Stocks in the setups that worked in days like today", ""]
        for r in sorted(good, key=lambda r: -r["similar_avg_10d"]):
            mask = st[r["setup"]]
            syms = [s for s in mask.columns if day in mask.index and bool(mask.loc[day, s])]
            syms = sorted(syms, key=lambda s: -float(f["rs_63"].loc[day].get(s, -9)))[:12]
            lines.append(f"- {r['setup']} ({r['similar_avg_10d']:+.2f}% vs SPY over 10 days in similar markets): "
                         + (", ".join(syms) or "none today"))
    (OUT / f"study-{day.date()}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
