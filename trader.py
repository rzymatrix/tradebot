#!/usr/bin/env python3
"""
trader.py - paper-only trade executor for the Claude watchlist.

Claude (the paper-watchlist-builder skill) decides WHAT to buy and writes watchlist.json.
This script decides NOTHING about stock picking. It only:
  1. checks safety (paper keys, market open, account OK, drawdown limit),
  2. cancels yesterday's unfilled entry orders,
  3. raises stops to breakeven on winners (+1R),
  4. places new bracket orders from today's watchlist, sized by fixed risk rules,
  5. logs everything.

Usage (from the folder this file is in):
  python trader.py              normal run
  python trader.py --dry-run    show what it would do, send no orders
  python trader.py --check-open exit code 0 if the US market is open now, 1 if not

Needs only the Python standard library. Keys are read from environment variables
ALPACA_API_KEY and ALPACA_SECRET_KEY (paper keys, starting with PK).
"""
import argparse
import csv
import datetime as dt
import json
import math
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------- hard limits
PAPER_BASE = "https://paper-api.alpaca.markets"   # never the live API
DATA_BASE = "https://data.alpaca.markets"

DEFAULTS = {
    "risk_per_trade": 0.01,       # max 1% of equity lost if the stop is hit
    "max_position_pct": 0.15,     # max 15% of equity in one stock
    "max_open_positions": 5,
    "max_new_per_day": 2,
    "max_drawdown": 0.10,         # no new buys once equity is 10% below start
    "min_reward_risk": 2.0,
    "max_stop_distance": 0.10,    # stop at most 10% below entry
    "max_chase": 0.02,            # skip if price already >2% above planned entry
}
# Even config.json cannot loosen these past these ceilings.
CEILINGS = {
    "risk_per_trade": 0.02,
    "max_position_pct": 0.25,
    "max_open_positions": 10,
    "max_new_per_day": 5,
    "max_drawdown": 0.20,
    "max_stop_distance": 0.15,
    "max_chase": 0.05,
}
ORDER_PREFIX = "pst-"
HERE = Path(__file__).resolve().parent
SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")


class ApiError(Exception):
    pass


DRY_RUN = False


def log(msg):
    print(f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def load_config():
    cfg = dict(DEFAULTS)
    path = HERE / "config.json"
    if path.exists():
        user = json.loads(path.read_text(encoding="utf-8"))
        for k, v in user.items():
            if k in cfg:
                cfg[k] = v
    for k, cap in CEILINGS.items():
        if cfg[k] > cap:
            log(f"config: {k}={cfg[k]} is above the hard ceiling, using {cap}")
            cfg[k] = cap
    if cfg["min_reward_risk"] < 1.5:
        cfg["min_reward_risk"] = 1.5
    return cfg


def api(method, url, body=None):
    """All network calls go through here. Only the paper and data hosts are allowed."""
    if not (url.startswith(PAPER_BASE + "/") or url.startswith(DATA_BASE + "/")):
        raise ApiError(f"refusing to call non-paper URL: {url}")
    if DRY_RUN and method != "GET":
        log(f"DRY RUN - would send {method} {url} {json.dumps(body) if body else ''}")
        return {"id": "dry-run", "status": "dry-run"}
    headers = {
        "APCA-API-KEY-ID": os.environ["ALPACA_API_KEY"],
        "APCA-API-SECRET-KEY": os.environ["ALPACA_SECRET_KEY"],
        "Accept": "application/json",
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            text = resp.read().decode()
            return json.loads(text) if text.strip() else None
    except urllib.error.HTTPError as e:
        raise ApiError(f"{method} {url} -> HTTP {e.code}: {e.read().decode(errors='replace')[:300]}")
    except urllib.error.URLError as e:
        raise ApiError(f"{method} {url} -> network error: {e.reason} (is the VPN on?)")


def parse_ts(s):
    s = s.replace("Z", "+00:00")
    s = re.sub(r"\.\d+", "", s)          # drop fractional seconds (Alpaca sends up to 9 digits)
    return dt.datetime.fromisoformat(s)


def check_keys():
    key = os.environ.get("ALPACA_API_KEY", "")
    secret = os.environ.get("ALPACA_SECRET_KEY", "")
    if not key or not secret:
        sys.exit("ALPACA_API_KEY / ALPACA_SECRET_KEY are not set. Open a new PowerShell window after setx.")
    if not key.startswith("PK"):
        sys.exit("ALPACA_API_KEY does not start with PK, so it is not a paper key. Refusing to run.")


# ---------------------------------------------------------------- state & logs
def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def save_state(state):
    if DRY_RUN:
        return
    (HERE / "state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")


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


TRADE_HEADER = ["timestamp", "action", "symbol", "qty", "entry", "stop", "target", "detail"]


def trade_log(action, symbol, qty="", entry="", stop="", target="", detail=""):
    append_csv("trades_log.csv",
               [dt.datetime.now().isoformat(timespec="seconds"), action, symbol, qty, entry, stop, target, detail],
               TRADE_HEADER)


# ---------------------------------------------------------------- helpers
def all_orders_flat(orders):
    """Open orders including bracket legs."""
    out = []
    for o in orders or []:
        out.append(o)
        out.extend(o.get("legs") or [])
    return out


def latest_price(symbol):
    r = api("GET", f"{DATA_BASE}/v2/stocks/{symbol}/trades/latest?feed=iex")
    return float(r["trade"]["p"])


def validate_candidate(c, cfg):
    """Return (ok, reason)."""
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


# ---------------------------------------------------------------- main steps
def cancel_stale_entries(open_orders, today, tz):
    for o in open_orders or []:
        cid = o.get("client_order_id") or ""
        if not cid.startswith(ORDER_PREFIX) or o.get("side") != "buy":
            continue
        if float(o.get("filled_qty") or 0) > 0:
            continue
        created = parse_ts(o["created_at"]).astimezone(tz).date()
        if created < today:
            log(f"{o['symbol']}: entry order from {created} never filled, cancelling")
            api("DELETE", f"{PAPER_BASE}/v2/orders/{o['id']}")
            trade_log("cancel_stale_entry", o["symbol"], o.get("qty", ""), detail=f"created {created}")


def manage_positions(positions, open_orders, state):
    flat = all_orders_flat(open_orders)
    trades = state.setdefault("trades", {})
    for p in positions or []:
        sym = p["symbol"]
        if float(p["qty"]) <= 0:
            continue
        info = trades.get(sym)
        if not info:
            log(f"{sym}: position not opened by this bot, leaving it alone")
            continue
        avg = float(p["avg_entry_price"])
        price = float(p["current_price"])
        risk = avg - float(info["stop"])
        unreal = float(p.get("unrealized_pl") or 0)
        log(f"{sym}: {p['qty']} sh @ {avg:.2f}, now {price:.2f}, P/L {unreal:+.2f}")
        if risk <= 0 or info.get("at_breakeven"):
            continue
        if price >= avg + risk:
            stop_leg = next((o for o in flat if o.get("symbol") == sym and o.get("side") == "sell"
                             and o.get("type") in ("stop", "stop_limit")
                             and o.get("status") in ("new", "accepted", "held", "pending_new")), None)
            if not stop_leg:
                log(f"{sym}: up 1R but no open stop order found, check it in the Alpaca dashboard")
                continue
            new_stop = round(avg, 2)
            if new_stop <= float(stop_leg["stop_price"]):
                continue
            log(f"{sym}: up 1R, raising stop {stop_leg['stop_price']} -> {new_stop} (breakeven)")
            api("PATCH", f"{PAPER_BASE}/v2/orders/{stop_leg['id']}", {"stop_price": f"{new_stop:.2f}"})
            info["at_breakeven"] = True
            trade_log("stop_to_breakeven", sym, p["qty"], avg, new_stop, info.get("target", ""))


def mark_closed(positions, open_orders, state):
    held = {p["symbol"] for p in positions or []}
    pending = {o["symbol"] for o in all_orders_flat(open_orders)}
    for sym, info in list(state.get("trades", {}).items()):
        if sym not in held and sym not in pending:
            log(f"{sym}: no position or open orders left, trade finished")
            trade_log("closed", sym, info.get("qty", ""), info.get("entry", ""), info.get("stop", ""),
                      info.get("target", ""), "see Alpaca activity for the exit price")
            state.setdefault("history", []).append(info | {"symbol": sym, "closed_seen": str(dt.date.today())})
            del state["trades"][sym]


def place_new_entries(cfg, account, positions, open_orders, todays_orders, state, today):
    equity = float(account["equity"])
    start = float(state["start_equity"])
    if equity < start * (1 - cfg["max_drawdown"]):
        log(f"CIRCUIT BREAKER: equity {equity:.0f} is more than {cfg['max_drawdown']:.0%} below start {start:.0f}. No new buys.")
        return

    wl_path = HERE / "watchlist.json"
    wl = load_json(wl_path, None)
    if not wl:
        log("No watchlist.json found, no new buys today.")
        return
    if wl.get("date") != today.isoformat():
        log(f"watchlist.json is dated {wl.get('date')}, not today ({today}). No new buys.")
        return
    regime = wl.get("regime") or {}
    posture = str(regime.get("posture", "")).lower()
    log(f"Regime: {posture or 'unknown'} - {regime.get('summary', '')}")
    if posture in ("cash", "defensive"):
        log("Posture is cash/defensive, no new buys.")
        return
    ceiling_pct = regime.get("exposure_ceiling_pct")
    if not isinstance(ceiling_pct, (int, float)):
        log("No exposure ceiling in watchlist, using 50%.")
        ceiling_pct = 50
    ceiling = max(0.0, min(float(ceiling_pct), 100.0)) / 100 * equity

    flat = all_orders_flat(open_orders)
    invested = sum(abs(float(p["market_value"])) for p in positions or [])
    pending_buys = [o for o in open_orders or [] if o.get("side") == "buy"]
    invested += sum(float(o.get("qty") or 0) * float(o.get("limit_price") or o.get("stop_price") or 0)
                    for o in pending_buys)
    busy = {p["symbol"] for p in positions or []} | {o["symbol"] for o in flat}
    slots = cfg["max_open_positions"] - len({p["symbol"] for p in positions or []} | {o["symbol"] for o in pending_buys})
    new_today = len({o["symbol"] for o in todays_orders or []
                     if (o.get("client_order_id") or "").startswith(ORDER_PREFIX) and o.get("side") == "buy"})

    for c in wl.get("candidates") or []:
        if new_today >= cfg["max_new_per_day"]:
            log(f"Reached {cfg['max_new_per_day']} new trades today, stopping.")
            break
        if slots <= 0:
            log(f"Already {cfg['max_open_positions']} positions/entries open, stopping.")
            break
        ok, why = validate_candidate(c, cfg)
        sym = str(c.get("symbol", "?")).upper().strip()
        if not ok:
            log(f"{sym}: rejected - {why}")
            trade_log("rejected", sym, detail=why)
            continue
        if sym in busy:
            log(f"{sym}: already held or has open orders, skipping")
            continue
        entry, stop, target = float(c["entry"]), float(c["stop"]), float(c["target"])
        try:
            price = latest_price(sym)
        except ApiError as e:
            log(f"{sym}: no price ({e}), skipping")
            continue
        if price <= stop:
            log(f"{sym}: price {price:.2f} already at/below stop {stop:.2f}, skipping")
            continue
        if price > entry * (1 + cfg["max_chase"]):
            log(f"{sym}: price {price:.2f} is more than {cfg['max_chase']:.0%} above entry {entry:.2f}, too late, skipping")
            continue

        risk_per_share = entry - stop
        qty = math.floor(equity * cfg["risk_per_trade"] / risk_per_share)
        qty = min(qty, math.floor(equity * cfg["max_position_pct"] / entry))
        qty = min(qty, math.floor(max(0.0, ceiling - invested) / entry))
        if qty < 1:
            log(f"{sym}: size works out below 1 share (exposure ceiling or risk limits), skipping")
            continue

        order = {
            "symbol": sym, "qty": str(qty), "side": "buy", "time_in_force": "gtc",
            "order_class": "bracket",
            "take_profit": {"limit_price": f"{target:.2f}"},
            "stop_loss": {"stop_price": f"{stop:.2f}"},
            "client_order_id": f"{ORDER_PREFIX}{today.isoformat()}-{sym}",
        }
        if price < entry:      # wait for the breakout
            order |= {"type": "stop_limit", "stop_price": f"{entry:.2f}",
                      "limit_price": f"{entry * 1.005:.2f}"}
            kind = f"buy-stop at {entry:.2f}"
        else:                  # breakout already happening, within the chase limit
            lim = min(price * 1.003, entry * (1 + cfg["max_chase"]))
            order |= {"type": "limit", "limit_price": f"{lim:.2f}"}
            kind = f"limit buy at {lim:.2f}"

        log(f"{sym}: {kind}, {qty} sh, stop {stop:.2f}, target {target:.2f} "
            f"(risk ${qty * risk_per_share:,.0f}) - {c.get('setup', '')}: {c.get('reason', '')}")
        try:
            res = api("POST", f"{PAPER_BASE}/v2/orders", order)
        except ApiError as e:
            log(f"{sym}: order rejected by Alpaca: {e}")
            trade_log("order_rejected", sym, qty, entry, stop, target, str(e)[:200])
            continue
        state.setdefault("trades", {})[sym] = {
            "date": today.isoformat(), "entry": entry, "stop": stop, "target": target, "qty": qty,
            "order_id": res.get("id"), "setup": c.get("setup", ""), "reason": c.get("reason", ""),
        }
        trade_log("order_placed", sym, qty, entry, stop, target, f"{kind}; {c.get('setup', '')}")
        busy.add(sym)
        invested += qty * entry
        slots -= 1
        new_today += 1


def main():
    global DRY_RUN
    ap = argparse.ArgumentParser(description="Paper-only executor for watchlist.json")
    ap.add_argument("--dry-run", action="store_true", help="send no orders, write no files")
    ap.add_argument("--check-open", action="store_true", help="exit 0 if market open, 1 if closed")
    args = ap.parse_args()
    DRY_RUN = args.dry_run

    check_keys()
    cfg = load_config()
    clock = api("GET", f"{PAPER_BASE}/v2/clock")
    now_ny = parse_ts(clock["timestamp"])
    today, tz = now_ny.date(), now_ny.tzinfo

    if args.check_open:
        log(f"Market is {'OPEN' if clock['is_open'] else 'CLOSED'} (New York time {now_ny:%Y-%m-%d %H:%M})")
        sys.exit(0 if clock["is_open"] else 1)

    log(f"=== trader.py run {'(DRY RUN) ' if DRY_RUN else ''}- New York time {now_ny:%Y-%m-%d %H:%M} ===")
    if not clock["is_open"] and not DRY_RUN:
        log(f"Market closed. Next open: {clock['next_open']}. Nothing to do.")
        return

    account = api("GET", f"{PAPER_BASE}/v2/account")
    if account.get("status") != "ACTIVE" or account.get("trading_blocked"):
        sys.exit(f"Account not tradable (status {account.get('status')}).")
    state = load_json(HERE / "state.json", {})
    state.setdefault("start_equity", float(account["equity"]))

    positions = api("GET", f"{PAPER_BASE}/v2/positions")
    open_orders = api("GET", f"{PAPER_BASE}/v2/orders?status=open&nested=true&limit=500")
    day_start = dt.datetime.combine(today, dt.time(0, 0), tzinfo=tz).isoformat()
    todays_orders = api("GET", f"{PAPER_BASE}/v2/orders?status=all&limit=500&after={urllib.request.quote(day_start)}")

    cancel_stale_entries(open_orders, today, tz)
    open_orders = api("GET", f"{PAPER_BASE}/v2/orders?status=open&nested=true&limit=500") if not DRY_RUN else open_orders
    manage_positions(positions, open_orders, state)
    mark_closed(positions, open_orders, state)
    place_new_entries(cfg, account, positions, open_orders, todays_orders, state, today)

    account = api("GET", f"{PAPER_BASE}/v2/account")
    eq, start = float(account["equity"]), float(state["start_equity"])
    log(f"Equity {eq:,.2f} ({(eq / start - 1):+.2%} since start {start:,.2f}), cash {float(account['cash']):,.2f}, "
        f"{len(positions or [])} positions")
    append_csv("equity_log.csv", [today.isoformat(), f"{eq:.2f}", account["cash"], len(positions or [])],
               ["date", "equity", "cash", "positions"])
    save_state(state)
    log("=== done ===")


if __name__ == "__main__":
    try:
        main()
    except ApiError as e:
        log(f"ERROR: {e}")
        sys.exit(2)
