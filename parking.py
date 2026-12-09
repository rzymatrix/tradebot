"""parking.py - idle cash of the main and risky books is parked in a fund instead of doing nothing.

  SPY above its 200-day average: RSP  (equal-weight S&P 500; the study's dip portfolio only beat
                                       the index by 5-6 points a year with idle money in it)
  SPY below:                      SGOV (0-3 month US Treasury bills: earns interest, barely moves)

Once a day, ~15-20 minutes before the US close (run_tournament.ps1), each book's parked money is set
to: book equity x (1 - park_reserve) - the book's other stocks, all of it in the fund for today's
market, none in the other one. Market-on-close orders, tagged ppk- (main) / rpk- (risky); a fund is
only traded when the change is at least 2% of the book (no churn), or to empty it. Parked funds are
not counted as "invested" (bots.Book.invested), so they never block a real buy: a new trade is
paid for by selling some of the fund at that day's close. Paper account only.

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


def yahoo_price(sym):
    import yfinance as yf
    hist = yf.Ticker(sym).history(period="1d", interval="1m")
    if hist.empty:
        hist = yf.Ticker(sym).history(period="5d", interval="1d")
    return float(hist["Close"].iloc[-1]) if not hist.empty else None


def plan(book, cfg, prices, switch):
    """[(fund, side, qty, target $)] for one book."""
    equity = book.equity(prices)
    other = book.invested(prices)
    total = max(0.0, equity * (1 - cfg.get("park_reserve", 0.1)) - other)
    use = bots.PARK_SYMBOL if switch["above"] else bots.SAFE_SYMBOL
    out = []
    for fund in bots.PARK_SYMBOLS:
        price = prices[fund]
        have = book.positions().get(fund, 0.0)
        target = total if fund == use else 0.0
        diff = target - have * price
        if target == 0:
            qty = int(have)                     # empty it completely
        elif abs(diff) < MIN_TRADE_PCT * equity:
            qty = 0
        else:
            qty = math.floor(abs(diff) / price)
        if qty >= 1:
            out.append((fund, "BUY" if diff > 0 else "SELL", qty, target))
    return equity, other, out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--force", action="store_true", help="act outside the time window (test)")
    a = ap.parse_args()
    now = dt.datetime.now(NY)
    today = now.date().isoformat()
    if not (a.dry or a.force):
        from tournament import WINDOW, minutes_to_close
        left = minutes_to_close(now)
        if left is None or not WINDOW[0] <= left <= WINDOW[1]:
            print(f"Not {WINDOW[0]}-{WINDOW[1]} minutes before the US close. Nothing to do.")
            return 0
        last = json.loads(STATE.read_text(encoding="utf-8")).get("last_day") if STATE.exists() else None
        if last == today:
            print(f"Already ran today ({today}).")
            return 0

    switch = spy_switch(max_age_min=10)
    print(describe(switch))
    fund_prices = {f: yahoo_price(f) for f in bots.PARK_SYMBOLS}
    if not all(fund_prices.values()):
        print(f"No Yahoo price for {[f for f, p in fund_prices.items() if not p]} - nothing done.")
        return 1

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
        prices.update(fund_prices)
        for name, cfg in bots.BOTS.items():
            prefix = cfg.get("extra_refs", {}).get("park")
            if not prefix:
                continue
            book = bots.Book(name, ledger)
            equity, other, orders = plan(book, cfg, prices, switch)
            held = ", ".join(f"{f} {book.positions().get(f, 0):g} sh" for f in bots.PARK_SYMBOLS)
            print(f"{cfg['label']}: equity {equity:,.0f}, stocks {other:,.0f}, parked: {held}")
            if not orders:
                print("  no change")
            # sells first, so the money for a buy is freed at the same close
            for fund, side, qty, target in sorted(orders, key=lambda o: o[1] != "SELL"):
                ref = f"{prefix}{today}-{fund}"
                if a.dry:
                    print(f"  would {side} {qty} {fund} market-on-close (target ${target:,.0f}, {ref})")
                    continue
                contract = Stock(fund, "SMART", "USD")
                if not ib.qualifyContracts(contract):
                    print(f"  {fund} unknown at IBKR - skipped")
                    continue
                t = ib.placeOrder(contract, Order(action=side, totalQuantity=qty, orderType="MOC", tif="DAY",
                                                  account=account, orderRef=ref))
                for _ in range(10):
                    ib.sleep(1)
                    if t.orderStatus.status in ("PreSubmitted", "Submitted", "Filled"):
                        break
                print(f"  {side} {qty} {fund} market-on-close (target ${target:,.0f}, {ref}) - {t.orderStatus.status}")
                if t.orderStatus.status not in ("PreSubmitted", "Submitted", "Filled"):
                    msgs = "; ".join(e.message for e in t.log if e.message)
                    print(f"  {fund}: market-on-close order failed (status {t.orderStatus.status or 'none'}) {msgs}")
    finally:
        ib.disconnect()
    if not a.dry:
        STATE.write_text(json.dumps({"last_day": today}), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
