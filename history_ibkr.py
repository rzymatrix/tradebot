"""history_ibkr.py - backfill the backtest's 5-minute price cache (backtest_data/) with older bars
from IBKR, so the intraday backtest and the nightly improvement gate see months, not 60 days.

Yahoo (backtest.update_cache, every night) only serves the last 60 days of 5-minute bars. IBKR's
historical data goes back years, also on the paper account. Prices of both match (within 0.02% on
the same bars); IBKR counts about 25% less volume (different exchanges), so IBKR volumes are scaled
per stock to Yahoo's on the days both cover. Only bars the cache doesn't already have are added,
so Yahoo's bars stay as they are. Read-only at IBKR (paper account, client id 21).

    python history_ibkr.py [--months 6]       takes ~30 minutes for 30 stocks (IBKR's pacing limits)
"""
import argparse
import sys
import time
from pathlib import Path

import pandas as pd

import backtest

HERE = Path(__file__).resolve().parent
NY = "America/New_York"
CLIENT_ID = 21
PAUSE = 11          # seconds between requests: IBKR allows ~60 historical requests per 10 minutes


def fetch(ib, contract, end, duration):
    bars = ib.reqHistoricalData(contract, endDateTime=end, durationStr=duration, barSizeSetting="5 mins",
                                whatToShow="TRADES", useRTH=True, timeout=60)
    if not bars:
        return pd.DataFrame()
    df = pd.DataFrame([{"Datetime": pd.Timestamp(b.date).tz_convert(NY), "Open": b.open, "High": b.high,
                        "Low": b.low, "Close": b.close, "Volume": float(b.volume)} for b in bars])
    return df.set_index("Datetime")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=6)
    ap.add_argument("--symbols", nargs="*")
    a = ap.parse_args()
    from ib_async import IB, Stock
    ib = IB()
    ib.connect("127.0.0.1", 4002, clientId=CLIENT_ID, timeout=20, readonly=True)
    if not all(x.startswith("DU") for x in ib.managedAccounts()):
        sys.exit("Not a paper account (must start with DU). Refusing to run.")
    try:
        for sym in a.symbols or backtest.universe():
            path = backtest.DATA / f"{sym}.csv"
            if not path.exists():
                print(f"{sym}: no Yahoo cache yet, skipped")
                continue
            have = backtest.read_cached(sym)
            contract = Stock(sym, "SMART", "USD")
            if not ib.qualifyContracts(contract):
                print(f"{sym}: unknown at IBKR")
                continue
            first_have = have.index.min()
            # start a week inside the cache (overlap days to scale the volume), then go back
            parts, end = [], (first_have + pd.Timedelta(days=7)).tz_convert("UTC").strftime("%Y%m%d %H:%M:%S UTC")
            for _ in range(a.months):
                try:
                    df = fetch(ib, contract, end, "1 M")
                except Exception as e:      # noqa: BLE001
                    print(f"{sym}: request failed ({e}), stopping this stock")
                    break
                time.sleep(PAUSE)
                if df.empty:
                    break
                parts.append(df)
                end = (df.index.min() - pd.Timedelta(minutes=5)).tz_convert("UTC").strftime("%Y%m%d %H:%M:%S UTC")
            if not parts:
                continue
            ibk = pd.concat(parts)
            ibk = ibk[~ibk.index.duplicated()].sort_index()
            overlap = ibk.join(have[["Volume"]].rename(columns={"Volume": "y"}), how="inner")
            overlap = overlap[(overlap["Volume"] > 0) & (overlap["y"] > 0)]
            scale = float((overlap["y"] / overlap["Volume"]).median()) if len(overlap) > 50 else 1.0
            older = ibk[ibk.index < first_have].copy()
            older["Volume"] = older["Volume"] * scale
            merged = pd.concat([older, have]).sort_index()
            merged.to_csv(path)
            days = len({t.date() for t in merged.index})
            print(f"{sym}: +{len(older)} older bars from IBKR (volume x{scale:.2f}), now {days} days "
                  f"from {merged.index.min().date()}")
    finally:
        ib.disconnect()
    return 0


if __name__ == "__main__":
    sys.exit(main())
