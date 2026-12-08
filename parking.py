"""parking.py - idle cash of the main and risky books goes into an equal-weight S&P 500 fund (RSP).

From the study sessions: the dip strategy beat the equal-weight index by 5-6 points a year, but
only with idle money parked in the index; idle cash at 0% threw most of the gain away. Every cash
switch tested over 22 years cost return, except SPY below its 200-day average, which halved the
worst drawdowns. So, once a day ~15-20 minutes before the US close (run_tournament.ps1):
  SPY above its 200dma: hold RSP = book equity x (1 - park_reserve) - the book's other stocks
  SPY below:            sell all RSP (cash)
Market-on-close orders, tagged ppk- (main) / rpk- (risky); trades only when the gap is at least
2% of the book, so it doesn't churn. RSP is not counted as "invested" by the bots' exposure limits
(bots.Book.invested), so it never blocks a real buy. Paper account only.

    python parking.py            act (only 12-25 minutes before the close, once a day)
    python parking.py --dry      show what it would do now, place nothing
"""
import argparse
import datetime as dt
import json
import math
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import bots
from market_switch import describe, spy_switch

HERE = Path(__file__).resolve().parent
STATE = HERE / "parking_state.json"
NY = ZoneInfo("America/New_York")
CLIENT_ID = 20
MIN_TRADE_PCT = 0.02


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--force", action="store_true", help="act outside the time window (test)")
    a = ap.parse_args()
    now = dt.datetime.now(NY)
    today = now.date().isoformat()
    if not (a.dry or a.force):
        from tournament import minutes_to_close
        left = minutes_to_close(now)
        if left is None or not 12 <= left <= 25:
            print("Not 12-25 minutes before the US close. Nothing to do.")
            return 0
        last = json.loads(STATE.read_text(encoding="utf-8")).get("last_day") if STATE.exists() else None
        if last == today:
            print(f"Already ran today ({today}).")
            return 0

    switch = spy_switch(max_age_min=10)
    print(describe(switch))
    import yfinance as yf
    hist = yf.Ticker(bots.PARK_SYMBOL).history(period="1d", interval="1m")
    if hist.empty:
        print(f"No {bots.PARK_SYMBOL} price from Yahoo - nothing done.")
        return 1
    price = float(hist["Close"].iloc[-1])

    from ib_async import IB, Order, Stock
    ib = IB()
    ib.connect("127.0.0.1", 4002, clientId=CLIENT_ID, timeout=20, readonly=a.dry)
    try:
        accounts = ib.managedAccounts()
        if not accounts or not all(x.startswith("DU") for x in accounts):
            sys.exit(f"Accounts {accounts} are not paper accounts (must start with DU). Refusing to run.")
        account = accounts[0]
        ledger = bots.sync_ledger(ib, dry_run=True, log=lambda m: None)
        prices = bots.account_prices(ib, account)
        prices[bots.PARK_SYMBOL] = price
        contract = Stock(bots.PARK_SYMBOL, "SMART", "USD")
        for name, cfg in bots.BOTS.items():
            prefix = cfg.get("extra_refs", {}).get("park")
            if not prefix:
                continue
            book = bots.Book(name, ledger)
            equity = book.equity(prices)
            other = book.invested(prices)
            have = book.positions().get(bots.PARK_SYMBOL, 0.0)
            target = max(0.0, equity * (1 - cfg.get("park_reserve", 0.1)) - other) if switch["above"] else 0.0
            diff = target - have * price
            qty = math.floor(abs(diff) / price)
            if diff < 0 and target == 0:
                qty = int(have)                       # sell all of it
            print(f"{cfg['label']}: equity {equity:,.0f}, stocks {other:,.0f}, {bots.PARK_SYMBOL} "
                  f"{have:g} sh (${have * price:,.0f}), target ${target:,.0f}")
            if qty < 1 or (target > 0 and abs(diff) < MIN_TRADE_PCT * equity):
                print(f"  no change")
                continue
            side = "BUY" if diff > 0 else "SELL"
            ref = f"{prefix}{today}-{bots.PARK_SYMBOL}"
            if a.dry:
                print(f"  would {side} {qty} {bots.PARK_SYMBOL} market-on-close ({ref})")
                continue
            if not ib.qualifyContracts(contract):
                print(f"  {bots.PARK_SYMBOL} unknown at IBKR - nothing done")
                return 1
            t = ib.placeOrder(contract, Order(action=side, totalQuantity=qty, orderType="MOC", tif="DAY",
                                              account=account, orderRef=ref))
            for _ in range(10):
                ib.sleep(1)
                if t.orderStatus.status in ("PreSubmitted", "Submitted", "Filled"):
                    break
            print(f"  {side} {qty} {bots.PARK_SYMBOL} market-on-close ({ref}) - {t.orderStatus.status}")
    finally:
        ib.disconnect()
    if not a.dry:
        STATE.write_text(json.dumps({"last_day": today}), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
