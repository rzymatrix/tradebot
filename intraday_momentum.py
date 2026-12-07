#!/usr/bin/env python3
"""
intraday_momentum.py - paper-only intraday momentum trader, run every 5 minutes by run_intraday.ps1.

Each run (US regular hours only, IB Gateway PAPER account only):
  1. cancels its own entry orders that did not fill since the last run,
  2. SELLS an intraday position when its last 5-minute bar closes below VWAP or below the 20-bar EMA,
  3. BUYS (limit order + protective stop) when a stock's last 5-minute bar closes back above both
     VWAP and the 20-bar EMA on volume at least 1.5x the recent average,
  4. from 10 minutes before the close: cancels everything and sells all intraday positions (flat overnight).

Follows Claude's latest (hourly) market check: no new buys unless today's watchlist.json exists and its
posture is not cash/defensive. Total holdings stay under its exposure ceiling. Exits always run.
Positions opened by trader_ibkr.py (swing trades) are never touched.

Two bots share the paper account (bots.py): --bot main (default) or --bot risky. Each bot sizes
trades from its own $100,000 book, only sells its own shares, and never buys a stock the other bot
holds or has orders in. The risky bot also buys on cash/defensive days.

Usage:
  python intraday_momentum.py [--bot risky]            normal run
  python intraday_momentum.py [--bot risky] --dry-run  show what it would do, send nothing, write nothing
Settings can be overridden in config.json / config_risky.json (keys starting with "intraday_").
"""
import argparse
import datetime as dt
import json
import math
import sys
from zoneinfo import ZoneInfo

from ib_async import IB, Stock, LimitOrder, MarketOrder, StopOrder

import bots
import trader_ibkr as base          # shared helpers: logging, CSV logs, paper-account constants
from trader_ibkr import log, load_json, HERE

CLIENT_ID = 8                       # per bot (bots.py): main 8, risky 18
REF = "pim-"                        # orderRef prefix for this bot's orders (risky: rim-)
STATE = HERE / "state_intraday.json"
BOT_NAME = "main"
BOT = bots.BOTS["main"]


def set_bot(name):
    global BOT_NAME, BOT, CLIENT_ID, REF, STATE
    BOT_NAME, BOT = name, bots.BOTS[name]
    CLIENT_ID, REF, STATE = BOT["intraday_client"], BOT["intraday_ref"], HERE / BOT["intraday_state"]
    base.set_bot(name)              # trade_log() writes this bot's trades log

DEFAULTS = {
    "intraday_universe": [
        "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA", "AMD", "AVGO", "NFLX",
        "JPM", "V", "MA", "COST", "LLY", "UNH", "XOM", "BAC", "WMT", "ORCL",
        "CRM", "ADBE", "QCOM", "MU", "PLTR", "UBER", "DIS", "KO", "PEP", "INTC",
    ],
    "intraday_position_pct": 0.05,      # each trade = 5% of equity
    "intraday_stop_atr": 1.5,           # protective stop = entry - 1.5 x ATR(14) of 5-minute bars
    "intraday_volume_mult": 1.5,        # breakout bar volume vs 20-bar average
    "intraday_no_entry_first_min": 15,  # no buys in the first 15 minutes after the open
    "intraday_no_entry_last_min": 30,   # no buys in the last 30 minutes
    "intraday_flatten_last_min": 10,    # sell everything this many minutes before the close
}
DRY_RUN = False


def load_cfg():
    cfg = dict(DEFAULTS)
    cfg.update(BOT["intraday_overrides"])
    path = HERE / BOT["config"]
    if path.exists():
        for k, v in json.loads(path.read_text(encoding="utf-8")).items():
            if k in cfg:
                cfg[k] = v
    cfg["intraday_position_pct"] = min(float(cfg["intraday_position_pct"]), 0.25)
    return cfg


def save_state(state):
    if not DRY_RUN:
        STATE.write_text(json.dumps(state, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- IBKR
def connect():
    ib = IB()
    try:
        ib.connect(base.HOST, base.PAPER_PORT, clientId=CLIENT_ID, timeout=20, readonly=DRY_RUN)
    except Exception as e:
        sys.exit(f"Cannot connect to IB Gateway on port {base.PAPER_PORT}: {e}")
    accounts = ib.managedAccounts()
    if not accounts or not all(a.startswith("DU") for a in accounts):
        ib.disconnect()
        sys.exit(f"Accounts {accounts} are not paper accounts (must start with DU). Refusing to run.")
    return ib, accounts[0]


def session_now(ib):
    """(is_open, now, session_start, session_end) from SPY's liquid hours (handles holidays/half days)."""
    [cd] = ib.reqContractDetails(Stock("SPY", "SMART", "USD"))[:1] or [None]
    if cd is None:
        raise RuntimeError("could not load SPY contract details")
    tz = ZoneInfo({"US/Eastern": "America/New_York"}.get(cd.timeZoneId, cd.timeZoneId or "America/New_York"))
    now = dt.datetime.now(tz)
    for seg in (cd.liquidHours or "").split(";"):
        if not seg or "CLOSED" in seg:
            continue
        try:
            a, b = seg.split("-")
            start = dt.datetime.strptime(a, "%Y%m%d:%H%M").replace(tzinfo=tz)
            end = dt.datetime.strptime(b, "%Y%m%d:%H%M").replace(tzinfo=tz)
        except ValueError:
            continue
        if start <= now < end:
            return True, now, start, end
    return False, now, None, None


def our_open_trades(ib):
    ib.reqAllOpenOrders()
    return [t for t in ib.openTrades() if (t.order.orderRef or "").startswith(REF)]


def cancel(ib, trade, why):
    log(f"{trade.contract.symbol}: cancel {trade.order.action} {trade.order.orderType} ({why})")
    if not DRY_RUN:
        ib.cancelOrder(trade.order)


def sell_market(ib, account, sym, qty, why, state):
    contract = Stock(sym, "SMART", "USD")
    ib.qualifyContracts(contract)
    log(f"{sym}: SELL {qty:g} at market - {why}")
    if not DRY_RUN:
        o = MarketOrder("SELL", qty, account=account, orderRef=f"{REF}exit-{sym}", tif="DAY")
        ib.placeOrder(contract, o)
    info = state.get("positions", {}).get(sym, {})
    base.trade_log("intraday_sell", sym, qty, info.get("entry", ""), info.get("stop", ""), "", why)


# ---------------------------------------------------------------- data + signals
def five_minute_bars(symbols):
    """{symbol: DataFrame of today's completed 5-minute bars} from Yahoo Finance."""
    import yfinance as yf
    df = yf.download(symbols, period="5d", interval="5m", auto_adjust=False,
                     group_by="ticker", progress=False, threads=True, prepost=False)
    out = {}
    ny_now = dt.datetime.now(ZoneInfo("America/New_York"))
    for s in symbols:
        try:
            sub = df[s] if s in df.columns.get_level_values(0) else df
            sub = sub.dropna(subset=["Close", "Volume"])
            sub.index = sub.index.tz_convert("America/New_York")
            # drop the bar still forming (its 5 minutes are not over yet)
            sub = sub[sub.index + dt.timedelta(minutes=5) <= ny_now]
            if len(sub):
                out[s] = sub
        except Exception:
            continue
    return out


def indicators(bars):
    """Signal values from the last two completed bars, or None if there is not enough data."""
    today = bars.index[-1].date()
    day = bars[bars.index.date == today]
    if len(day) < 3 or len(bars) < 25:
        return None
    typical = (day["High"] + day["Low"] + day["Close"]) / 3
    cum_v = day["Volume"].cumsum()
    if cum_v.iloc[-1] <= 0:
        return None
    vwap = (typical * day["Volume"]).cumsum() / cum_v
    ema = bars["Close"].ewm(span=20, adjust=False).mean()
    prev_close = bars["Close"].shift(1)
    tr = (bars["High"] - bars["Low"]).combine((bars["High"] - prev_close).abs(), max) \
        .combine((bars["Low"] - prev_close).abs(), max)
    atr = tr.rolling(14).mean()
    avg_vol = bars["Volume"].iloc[-21:-1].mean()
    v = {
        "close": float(bars["Close"].iloc[-1]),
        "prev_close": float(bars["Close"].iloc[-2]),
        "vwap": float(vwap.iloc[-1]),
        "prev_vwap": float(vwap.iloc[-2]),
        "ema": float(ema.iloc[-1]),
        "prev_ema": float(ema.iloc[-2]),
        "atr": float(atr.iloc[-1]),
        "volume": float(bars["Volume"].iloc[-1]),
        "avg_volume": float(avg_vol),
        "bar_time": bars.index[-1].strftime("%H:%M"),
    }
    if any(math.isnan(x) for x in v.values() if isinstance(x, float)):
        return None
    return v


def is_buy(v, cfg):
    above_now = v["close"] > v["vwap"] and v["close"] > v["ema"]
    above_before = v["prev_close"] > v["prev_vwap"] and v["prev_close"] > v["prev_ema"]
    vol_ok = v["avg_volume"] > 0 and v["volume"] >= cfg["intraday_volume_mult"] * v["avg_volume"]
    return above_now and not above_before and vol_ok


def is_sell(v):
    return v["close"] < v["vwap"] or v["close"] < v["ema"]


# ---------------------------------------------------------------- main
def main():
    global DRY_RUN
    ap = argparse.ArgumentParser(description="Paper-only intraday momentum trader")
    ap.add_argument("--dry-run", action="store_true", help="send no orders, write no files")
    ap.add_argument("--bot", choices=sorted(bots.BOTS), default="main", help="which bot's book to trade")
    args = ap.parse_args()
    DRY_RUN = args.dry_run
    base.DRY_RUN = DRY_RUN                         # trade_log() in trader_ibkr respects this
    set_bot(args.bot)
    cfg = load_cfg()

    ib, account = connect()
    try:
        is_open, now, start, end = session_now(ib)
        log(f"=== intraday_momentum.py {'(DRY RUN) ' if DRY_RUN else ''}- bot {BOT_NAME} - {account} - "
            f"NY {now:%Y-%m-%d %H:%M} ===")
        if not is_open:
            log("Market closed. Nothing to do.")
            return
        today = now.date().isoformat()
        state = load_json(STATE, {})
        if state.get("date") != today:
            state = {"date": today, "positions": {}}     # positions are always flat overnight
        mine = state["positions"]

        # this bot's shares only (from its book), so it never sells the other bot's position
        ledger = bots.sync_ledger(ib, DRY_RUN, log)
        book = bots.Book(BOT_NAME, ledger)
        held = book.positions()
        trades = our_open_trades(ib)

        # 1. cancel entry orders that did not fill since the last run
        for t in trades:
            if t.order.action == "BUY" and t.orderStatus.filled == 0 and not t.order.parentId:
                cancel(ib, t, "entry not filled within 5 minutes")
                mine.pop(t.contract.symbol, None)
        if not DRY_RUN:
            ib.sleep(1)
            trades = our_open_trades(ib)

        # forget positions that the stop already closed
        for sym in [s for s in mine if held.get(s, 0) <= 0]:
            if not any(t.contract.symbol == sym and t.order.action == "BUY" for t in trades):
                log(f"{sym}: intraday position gone (stop filled or order cancelled)")
                del mine[sym]

        def exit_position(sym, why):
            for t in trades:
                if t.contract.symbol == sym and t.order.action == "SELL":
                    cancel(ib, t, "replaced by exit")
            qty = held.get(sym, 0)
            if qty > 0:
                sell_market(ib, account, sym, qty, why, state)
            mine.pop(sym, None)

        # 4. flat before the close
        if now >= end - dt.timedelta(minutes=cfg["intraday_flatten_last_min"]):
            log("Close is near: cancelling all intraday orders and selling intraday positions.")
            for t in trades:
                if t.order.action == "BUY":
                    cancel(ib, t, "end of day")
            for sym in list(mine):
                exit_position(sym, "end of day, flat overnight")
            save_state(state)
            return

        swing = set((load_json(HERE / BOT["swing_state"], {}).get("trades") or {}).keys())
        universe = list(dict.fromkeys([s.upper() for s in cfg["intraday_universe"]]))
        wl = load_json(HERE / BOT["watchlist"], None) or {}
        if wl.get("date") == today:
            universe += [str(c.get("symbol", "")).upper() for c in wl.get("candidates") or []
                         if c.get("symbol") and str(c.get("symbol")).upper() not in universe]
        symbols = list(dict.fromkeys(universe + list(mine)))
        bars = five_minute_bars(symbols)
        log(f"5-minute bars loaded for {len(bars)}/{len(symbols)} symbols")

        # 2. exits
        for sym in list(mine):
            v = indicators(bars[sym]) if sym in bars else None
            if v is None:
                log(f"{sym}: no fresh 5-minute data, keeping position (stop is in place)")
                continue
            if is_sell(v):
                exit_position(sym, f"5m close {v['close']:.2f} below VWAP {v['vwap']:.2f} or EMA20 {v['ema']:.2f}")

        # 3. entries - only when Claude's latest market check allows buying
        wl_today = wl.get("date") == today
        posture = str((wl.get("regime") or {}).get("posture", "")).lower() if wl_today else ""
        if not wl_today and BOT["need_watchlist"]:
            log("No watchlist for today yet (Claude's market check), no new intraday buys.")
        elif posture in ("cash", "defensive") and not BOT["allow_cash_posture"]:
            log(f"Market check says '{posture}', no new intraday buys.")
        elif now < start + dt.timedelta(minutes=cfg["intraday_no_entry_first_min"]):
            log("Too soon after the open, no new buys yet.")
        elif now >= end - dt.timedelta(minutes=cfg["intraday_no_entry_last_min"]):
            log("Too close to the close, no new buys.")
        else:
            prices = bots.account_prices(ib, account)
            equity = book.equity(prices)
            ceiling_pct = (wl.get("regime") or {}).get("exposure_ceiling_pct") if wl_today else None
            ceiling_pct = float(ceiling_pct) if isinstance(ceiling_pct, (int, float)) else 50.0
            ceiling_pct = max(ceiling_pct, float(BOT["min_exposure_pct"]))
            budget = max(0.0, min(ceiling_pct, 100.0)) / 100 * equity
            invested = book.market_value(prices)
            # also skip anything the other bot holds or has orders in (IBKR would merge the positions)
            taken = {p.contract.symbol for p in ib.positions(account) if p.position} | \
                    {t.contract.symbol for t in ib.openTrades() if not t.isDone()}
            busy = set(held) | set(mine) | swing | {t.contract.symbol for t in trades} | taken
            if posture in ("cash", "defensive"):
                log(f"Market check says '{posture}', but the {BOT['label']} bot buys anyway "
                    f"(up to {ceiling_pct:.0f}% of its book).")
            for sym in universe:
                if sym in busy or sym not in bars:
                    continue
                v = indicators(bars[sym])
                if v is None or not is_buy(v, cfg):
                    continue
                price = v["close"]
                stop = round(price - cfg["intraday_stop_atr"] * v["atr"], 2)
                qty = math.floor(min(equity * cfg["intraday_position_pct"], budget - invested) / price)
                if qty < 1 or stop <= 0 or stop >= price:
                    log(f"{sym}: buy signal but no room under the {ceiling_pct:.0f}% exposure ceiling")
                    continue
                lim = round(price * 1.003, 2)
                contract = Stock(sym, "SMART", "USD")
                if not ib.qualifyContracts(contract):
                    continue
                log(f"{sym}: BUY {qty} limit {lim:.2f}, stop {stop:.2f} - 5m bar {v['bar_time']} closed "
                    f"{price:.2f} above VWAP {v['vwap']:.2f} & EMA20 {v['ema']:.2f}, "
                    f"volume {v['volume'] / max(v['avg_volume'], 1):.1f}x")
                if not DRY_RUN:
                    parent = LimitOrder("BUY", qty, lim, account=account, tif="DAY",
                                        orderRef=f"{REF}{today}-{sym}", transmit=False)
                    parent.orderId = ib.client.getReqId()
                    child = StopOrder("SELL", qty, stop, account=account, tif="DAY",
                                      orderRef=f"{REF}{today}-{sym}-stop", parentId=parent.orderId,
                                      transmit=True)
                    entry_trade = ib.placeOrder(contract, parent)
                    ib.placeOrder(contract, child)
                    # wait for IBKR to accept it: disconnecting straight away lost orders on 07 Dec
                    for _ in range(10):
                        ib.sleep(0.5)
                        if entry_trade.orderStatus.status in ("PreSubmitted", "Submitted", "Filled"):
                            break
                    status = entry_trade.orderStatus.status or "no answer"
                    log(f"{sym}: order status {status}")
                    if status not in ("PreSubmitted", "Submitted", "Filled"):
                        log(f"WARNING: {sym} intraday buy was not accepted by IBKR (status {status})")
                mine[sym] = {"entry": lim, "stop": stop, "qty": qty, "time": now.strftime("%H:%M")}
                base.trade_log("intraday_buy", sym, qty, lim, stop, "", f"momentum 5m {v['bar_time']}")
                busy.add(sym)
                invested += qty * lim

        save_state(state)
        log(f"Intraday positions: {', '.join(mine) or 'none'}")
        log("=== done ===")
    finally:
        ib.disconnect()


if __name__ == "__main__":
    main()
