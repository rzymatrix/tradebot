#!/usr/bin/env python3
"""
trader_ibkr.py - paper-only trade executor for the Claude watchlist, via IB Gateway.

Claude (paper-watchlist-builder skill) decides WHAT to buy and writes watchlist.json.
This script only:
  1. checks safety (Gateway paper port 4002, paper account "DU...", market open),
  2. cancels unfilled entry orders from earlier days,
  3. raises stops to breakeven on winners (+1R),
  4. places new bracket orders (entry + stop-loss + target) from today's watchlist,
  5. logs everything.

Two bots share the paper account, each with its own $100,000 book (see bots.py):
--bot main (default, careful rules) or --bot risky (looser rules, for comparison).
Each bot only sees and manages its own shares and orders.

Usage (IB Gateway open and logged in to the PAPER account):
  python trader_ibkr.py [--bot risky]              normal run
  python trader_ibkr.py [--bot risky] --dry-run    show what it would do, send nothing, write nothing
  python trader_ibkr.py --check-open               exit 0 if the US market is open now, 1 if not

Needs: pip install ib_async yfinance
"""
import argparse
import csv
import datetime as dt
import json
import math
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

from types import SimpleNamespace

from ib_async import IB, Stock

import bots
from market_switch import describe, spy_switch

# ---------------------------------------------------------------- hard limits
HOST = "127.0.0.1"
PAPER_PORT = 4002          # IB Gateway PAPER. Live (4001) is never used.
CLIENT_ID = 7              # per bot (bots.py), kept fixed: IBKR only lets the same client id modify its own orders
CHECK_CLIENT_ID = 10       # read-only --check-open (8/18 intraday, 9 daily_report, 11 health_check, 17 risky swing)
NY = ZoneInfo("America/New_York")

DEFAULTS = {
    "risk_per_trade": 0.01,       # max 1% of equity lost if the stop is hit
    "max_position_pct": 0.15,     # max 15% of equity in one stock
    # No limit on new trades per day, open positions or drawdown (removed at the user's request).
    "min_reward_risk": 2.0,
    "max_stop_distance": 0.10,
    "max_chase": 0.02,            # skip if price already >2% above planned entry
}
CEILINGS = {
    "risk_per_trade": 0.02, "max_position_pct": 0.25, "max_stop_distance": 0.15, "max_chase": 0.05,
}
REF_PREFIX = "pst-"        # orderRef tag on every order this bot places: pst-YYYY-MM-DD-SYMBOL (risky: rst-)
HERE = Path(__file__).resolve().parent
SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")
DRY_RUN = False
BOT_NAME = "main"
BOT = bots.BOTS["main"]


def set_bot(name):
    """Switch every per-bot setting (tags, client id, files) to bot `name`."""
    global BOT_NAME, BOT, REF_PREFIX, CLIENT_ID
    BOT_NAME, BOT = name, bots.BOTS[name]
    REF_PREFIX, CLIENT_ID = BOT["swing_ref"], BOT["swing_client"]


def log(msg):
    print(f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def load_config():
    cfg = dict(DEFAULTS)
    cfg.update(BOT["swing_overrides"])
    path = HERE / BOT["config"]
    if path.exists():
        for k, v in json.loads(path.read_text(encoding="utf-8")).items():
            if k in cfg:
                cfg[k] = v
    for k, cap in CEILINGS.items():
        if cfg[k] > cap:
            log(f"config: {k}={cfg[k]} is above the hard ceiling, using {cap}")
            cfg[k] = cap
    cfg["min_reward_risk"] = max(cfg["min_reward_risk"], 1.5)
    return cfg


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def save_state(state):
    if not DRY_RUN:
        (HERE / BOT["swing_state"]).write_text(json.dumps(state, indent=2), encoding="utf-8")


def append_csv(name, row, header):
    if DRY_RUN:
        return
    path = HERE / name
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerow(row)


def upsert_daily_csv(name, row, header):
    """One row per date: replace today's row if it exists (the bot runs every 5 minutes)."""
    if DRY_RUN:
        return
    path = HERE / name
    rows = []
    if path.exists():
        with path.open(newline="", encoding="utf-8") as f:
            rows = [r for r in csv.reader(f)][1:]
    rows = [r for r in rows if r and r[0] != row[0]] + [[str(v) for v in row]]
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def trade_log(action, symbol, qty="", entry="", stop="", target="", detail=""):
    append_csv(BOT["trades_log"],
               [dt.datetime.now().isoformat(timespec="seconds"), action, symbol, qty, entry, stop, target, detail],
               ["timestamp", "action", "symbol", "qty", "entry", "stop", "target", "detail"])


def validate_candidate(c, cfg):
    try:
        sym = str(c["symbol"]).upper().strip()
        entry, stop, target = float(c["entry"]), float(c["stop"]), float(c["target"])
    except (KeyError, TypeError, ValueError):
        return False, "missing or non-numeric symbol/entry/stop/target"
    if not SYMBOL_RE.match(sym):
        return False, f"bad symbol {sym!r}"
    if not (0 < stop < entry < target):
        return False, "needs 0 < stop < entry < target"
    if (entry - stop) / entry > cfg["max_stop_distance"]:
        return False, f"stop more than {cfg['max_stop_distance']:.0%} below entry"
    rr = (target - entry) / (entry - stop)
    if rr < cfg["min_reward_risk"]:
        return False, f"reward/risk {rr:.2f} below {cfg['min_reward_risk']}"
    return True, ""


# ---------------------------------------------------------------- IBKR helpers
def connect(client_id=CLIENT_ID):
    ib = IB()
    try:
        ib.connect(HOST, PAPER_PORT, clientId=client_id, timeout=20, readonly=DRY_RUN)
    except Exception as e:
        sys.exit(f"Cannot connect to IB Gateway on port {PAPER_PORT}: {e}. "
                 "Is IB Gateway open and logged in to the PAPER account?")
    accounts = ib.managedAccounts()
    if not accounts or not all(a.startswith("DU") for a in accounts):
        ib.disconnect()
        sys.exit(f"Accounts {accounts} are not paper accounts (must start with DU). Refusing to run.")
    return ib, accounts[0]


def market_open_now(ib):
    """Use SPY's liquid (regular) trading hours from IBKR, which include holidays and half days."""
    [cd] = ib.reqContractDetails(Stock("SPY", "SMART", "USD"))[:1] or [None]
    if cd is None:
        raise RuntimeError("could not load SPY contract details")
    tz = ZoneInfo({"US/Eastern": "America/New_York"}.get(cd.timeZoneId, cd.timeZoneId or "America/New_York"))
    now = dt.datetime.now(tz)
    for seg in (cd.liquidHours or "").split(";"):
        if not seg or "CLOSED" in seg:
            continue
        try:
            start_s, end_s = seg.split("-")
            start = dt.datetime.strptime(start_s, "%Y%m%d:%H%M").replace(tzinfo=tz)
            end = dt.datetime.strptime(end_s, "%Y%m%d:%H%M").replace(tzinfo=tz)
        except ValueError:
            continue
        if start <= now < end:
            return True, now
    return False, now


def last_price(ib, contract):
    """Yahoo Finance first (free, near real time); IBKR delayed data as a fallback."""
    try:
        import yfinance as yf
        hist = yf.Ticker(contract.symbol).history(period="1d", interval="1m")
        if len(hist):
            return float(hist["Close"].iloc[-1])
    except Exception as e:
        log(f"{contract.symbol}: Yahoo price failed ({e}), trying IBKR delayed data")
    ib.reqMarketDataType(3)
    t = ib.reqMktData(contract, "", False, False)
    ib.sleep(3)
    p = t.last if t.last == t.last and t.last else t.close
    ib.cancelMktData(contract)
    if not p or p != p:
        raise RuntimeError("no price")
    return float(p)


def our_trades(ib):
    ib.reqAllOpenOrders()
    return [t for t in ib.openTrades() if (t.order.orderRef or "").startswith(REF_PREFIX)]


def ref_date(ref):
    m = re.match(re.escape(REF_PREFIX) + r"(\d{4}-\d{2}-\d{2})-", ref or "")
    return dt.date.fromisoformat(m.group(1)) if m else None


# ---------------------------------------------------------------- main steps
def cancel_stale_entries(ib, trades, today):
    for t in trades:
        o = t.order
        if o.action != "BUY" or o.parentId:
            continue
        d = ref_date(o.orderRef)
        if d and d < today and t.orderStatus.filled == 0:
            log(f"{t.contract.symbol}: entry from {d} never filled, cancelling (its stop/target go with it)")
            if not DRY_RUN:
                ib.cancelOrder(o)
            trade_log("cancel_stale_entry", t.contract.symbol, o.totalQuantity, detail=f"placed {d}")


def manage_positions(ib, portfolio, trades, state):
    info_all = state.setdefault("trades", {})
    for item in portfolio:
        sym, qty = item.contract.symbol, item.position
        if qty <= 0:
            continue
        info = info_all.get(sym)
        if not info:
            log(f"{sym}: position not opened by this bot, leaving it alone")
            continue
        avg, price = float(item.averageCost), float(item.marketPrice)
        log(f"{sym}: {qty:g} sh @ {avg:.2f}, now {price:.2f}, P/L {item.unrealizedPNL:+.2f}")
        risk = avg - float(info["stop"])
        if risk <= 0 or info.get("at_breakeven") or price < avg + risk:
            continue
        stop_trade = next((t for t in trades if t.contract.symbol == sym and t.order.action == "SELL"
                           and t.order.orderType in ("STP", "STP LMT")), None)
        if not stop_trade:
            log(f"{sym}: up 1R but no open stop order found - check it in IBKR")
            continue
        new_stop = round(avg, 2)
        if new_stop <= stop_trade.order.auxPrice:
            continue
        log(f"{sym}: up 1R, raising stop {stop_trade.order.auxPrice} -> {new_stop} (breakeven)")
        if not DRY_RUN:
            stop_trade.order.auxPrice = new_stop
            ib.placeOrder(stop_trade.contract, stop_trade.order)
        info["at_breakeven"] = True
        trade_log("stop_to_breakeven", sym, qty, avg, new_stop, info.get("target", ""))


def mark_closed(portfolio, trades, state):
    held = {i.contract.symbol for i in portfolio if i.position}
    pending = {t.contract.symbol for t in trades}
    for sym, info in list(state.get("trades", {}).items()):
        if sym not in held and sym not in pending:
            log(f"{sym}: no position or open orders left, trade finished")
            trade_log("closed", sym, info.get("qty", ""), info.get("entry", ""), info.get("stop", ""),
                      info.get("target", ""), "see IBKR trade history for the exit price")
            state.setdefault("history", []).append(info | {"symbol": sym, "closed_seen": str(dt.date.today())})
            del state["trades"][sym]


def place_new_entries(ib, account, cfg, equity, portfolio, trades, state, today, taken=()):
    """`taken` = symbols the whole account holds or has orders in (either bot): never bought here,
    because IBKR would merge the two bots' shares into one position."""
    if BOT.get("swing_entries", "watchlist") != "watchlist":
        log(f"{BOT['label']} bot's swing money trades {BOT['swing_entries']} (tournament.py near the close); "
            "no new watchlist entries here.")
        return
    wl_name = BOT["watchlist"]
    wl = load_json(HERE / wl_name, None)
    if not wl:
        log(f"No {wl_name} found, no new buys today.")
        return
    if wl.get("date") != today.isoformat():
        log(f"{wl_name} is dated {wl.get('date')}, not today ({today}). No new buys.")
        return
    regime = wl.get("regime") or {}
    posture = str(regime.get("posture", "")).lower()
    log(f"Regime: {posture or 'unknown'} - {regime.get('summary', '')}")
    # The one market switch (market_switch.py, from 22 years of data): SPY above its 200-day
    # average -> full size; below -> half size and at most 50% of the book. The analysis's
    # posture no longer stops swing buys (every "go to cash" signal tested cost return).
    switch = spy_switch()
    size_factor = switch["factor"]
    ceiling_pct = 100.0 if switch["above"] else 100.0 * switch["factor"]
    log(describe(switch) + f" (posture from the analysis: {posture or 'unknown'}, not used for swing buys)")
    ceiling = ceiling_pct / 100 * equity

    held = {i.contract.symbol for i in portfolio if i.position}
    pending_buys = [t for t in trades if t.order.action == "BUY" and not t.order.parentId]
    invested = sum(abs(float(i.marketValue)) for i in portfolio
                   if i.position and i.contract.symbol != bots.PARK_SYMBOL)     # the index fund is cash
    invested += sum(t.order.totalQuantity * (t.order.lmtPrice or 0) for t in pending_buys)
    busy = held | {t.contract.symbol for t in trades} | set(taken)
    placed_today = state.setdefault("placed", {}).setdefault(today.isoformat(), [])
    rejected_today = state.setdefault("rejected", {}).setdefault(today.isoformat(), [])
    for old in [d for d in state["placed"] if d < (today - dt.timedelta(days=30)).isoformat()]:
        del state["placed"][old]
    for old in [d for d in state["rejected"] if d != today.isoformat()]:
        del state["rejected"][old]

    for c in wl.get("candidates") or []:
        ok, why = validate_candidate(c, cfg)
        sym = str(c.get("symbol", "?")).upper().strip()
        if not ok:
            log(f"{sym}: rejected - {why}")
            if sym not in rejected_today:          # runs every 5 min: log to CSV once a day
                trade_log("rejected", sym, detail=why)
                rejected_today.append(sym)
            continue
        if sym in busy or sym in placed_today:
            log(f"{sym}: already held, pending, traded today or used by the other bot - skipping")
            continue
        contract = Stock(sym, "SMART", "USD")
        if not ib.qualifyContracts(contract):
            log(f"{sym}: IBKR doesn't know this US stock, skipping")
            continue
        entry, stop, target = float(c["entry"]), float(c["stop"]), float(c["target"])
        try:
            price = last_price(ib, contract)
        except Exception as e:
            log(f"{sym}: no price ({e}), skipping")
            continue
        if price <= stop:
            log(f"{sym}: price {price:.2f} already at/below stop {stop:.2f}, skipping")
            continue
        if price > entry * (1 + cfg["max_chase"]):
            log(f"{sym}: price {price:.2f} is more than {cfg['max_chase']:.0%} above entry {entry:.2f}, too late")
            continue

        qty = math.floor(equity * cfg["risk_per_trade"] * size_factor / (entry - stop))
        qty = min(qty, math.floor(equity * cfg["max_position_pct"] * size_factor / entry))
        qty = min(qty, math.floor(max(0.0, ceiling - invested) / entry))
        if qty < 1:
            log(f"{sym}: size works out below 1 share (exposure ceiling or risk limits), skipping")
            continue

        ref = f"{REF_PREFIX}{today.isoformat()}-{sym}"
        if price < entry:      # wait for the breakout: buy-stop-limit at entry
            lim = round(entry * 1.005, 2)
            kind = f"buy-stop at {entry:.2f}"
        else:                  # breaking out now, within the chase limit
            lim = round(min(price * 1.003, entry * (1 + cfg["max_chase"])), 2)
            kind = f"limit buy at {lim:.2f}"
        bracket = ib.bracketOrder("BUY", qty, lim, round(target, 2), round(stop, 2),
                                  tif="GTC", orderRef=ref, account=account)
        if price < entry:
            parent = bracket[0]
            parent.orderType = "STP LMT"
            parent.auxPrice = round(entry, 2)

        log(f"{sym}: {kind}, {qty} sh, stop {stop:.2f}, target {target:.2f} "
            f"(risk ${qty * (entry - stop):,.0f}) - {c.get('setup', '')}: {c.get('reason', '')}")
        if DRY_RUN:
            log(f"DRY RUN - would place bracket for {sym}")
        else:
            placed = [ib.placeOrder(contract, o) for o in bracket]
            ib.sleep(2)
            status = placed[0].orderStatus.status
            errors = [e.message for t in placed for e in t.log if e.errorCode]
            if status in ("Cancelled", "Inactive", "ApiCancelled"):
                log(f"{sym}: IBKR did not accept the order ({status}): {'; '.join(errors)[:300]}")
                trade_log("order_rejected", sym, qty, entry, stop, target, f"{status} {'; '.join(errors)[:200]}")
                continue
            log(f"{sym}: order status {status}" + (f" - IBKR notes: {'; '.join(errors)[:300]}" if errors else ""))
        state.setdefault("trades", {})[sym] = {
            "date": today.isoformat(), "entry": entry, "stop": stop, "target": target, "qty": qty,
            "setup": c.get("setup", ""), "reason": c.get("reason", ""),
        }
        placed_today.append(sym)
        trade_log("order_placed", sym, qty, entry, stop, target, f"{kind}; {c.get('setup', '')}")
        busy.add(sym)
        invested += qty * entry


def main():
    global DRY_RUN
    ap = argparse.ArgumentParser(description="Paper-only IBKR executor for watchlist.json")
    ap.add_argument("--dry-run", action="store_true", help="send no orders, write no files")
    ap.add_argument("--check-open", action="store_true", help="exit 0 if market open, 1 if closed")
    ap.add_argument("--bot", choices=sorted(n for n, b in bots.BOTS.items() if "watchlist" in b), default="main", help="which bot's book to trade")
    args = ap.parse_args()
    DRY_RUN = args.dry_run or args.check_open
    set_bot(args.bot)

    cfg = load_config()
    # --check-open is read-only and runs at the same minute as the 5-minute trader,
    # so it uses its own client id instead of 7 (IBKR rejects a duplicate id).
    ib, account = connect(CHECK_CLIENT_ID if args.check_open else CLIENT_ID)
    try:
        is_open, now_ny = market_open_now(ib)
        today = now_ny.date()
        if args.check_open:
            log(f"Market is {'OPEN' if is_open else 'CLOSED'} (New York time {now_ny:%Y-%m-%d %H:%M})")
            sys.exit(0 if is_open else 1)

        log(f"=== trader_ibkr.py {'(DRY RUN) ' if DRY_RUN else ''}- bot {BOT_NAME} - account {account} - "
            f"New York time {now_ny:%Y-%m-%d %H:%M} ===")
        if not is_open and not DRY_RUN:
            log("Market closed. Nothing to do.")
            return

        # This bot's own book (bots.py): its cash and shares, not the whole account's.
        ledger = bots.sync_ledger(ib, DRY_RUN, log)
        book = bots.Book(BOT_NAME, ledger)
        prices = bots.account_prices(ib, account)
        equity = book.equity(prices)
        state = load_json(HERE / BOT["swing_state"], {})

        portfolio = [SimpleNamespace(contract=SimpleNamespace(symbol=s), position=q,
                                     averageCost=book.avg[s], marketPrice=prices.get(s, book.avg[s]),
                                     marketValue=q * prices.get(s, book.avg[s]),
                                     unrealizedPNL=(prices.get(s, book.avg[s]) - book.avg[s]) * q)
                     for s, q in book.positions().items()]
        trades = our_trades(ib)
        cancel_stale_entries(ib, trades, today)
        if not DRY_RUN:
            ib.sleep(2)
            trades = our_trades(ib)
        taken = {p.contract.symbol for p in ib.positions(account) if p.position} | \
                {t.contract.symbol for t in ib.openTrades() if not t.isDone()}
        manage_positions(ib, portfolio, trades, state)
        mark_closed(portfolio, trades, state)
        place_new_entries(ib, account, cfg, equity, portfolio, trades, state, today, taken)

        start = book.capital
        log(f"{BOT['label']} book: equity {equity:,.2f} ({equity / start - 1:+.2%} since start {start:,.0f}), "
            f"cash {book.cash:,.2f}, {len(portfolio)} positions")
        for problem in bots.reconcile(ib, account, ledger):
            log(f"WARNING: {problem}")
        upsert_daily_csv(BOT["equity_log"], [today.isoformat(), f"{equity:.2f}", f"{book.cash:.2f}", len(portfolio)],
                         ["date", "equity", "cash", "positions"])
        save_state(state)
        log("=== done ===")
    finally:
        ib.disconnect()


if __name__ == "__main__":
    main()
