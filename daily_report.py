"""
daily_report.py - end-of-day summary of the IBKR PAPER account. READ-ONLY: places no orders.

Prints a short message (for a phone notification) with:
  - today's fills: bought / sold, quantity, price, realized P&L on sells
  - open positions with unrealized P&L
  - account value and today's gain/loss

Run:  python daily_report.py                 (short message, one line per section)
      python daily_report.py --full          (adds the detailed lines)
      python daily_report.py --telegram      (also sends the full report to Telegram)
      python daily_report.py --telegram-setup  (prints your chat id after you message the bot)

Telegram needs two user environment variables (set them yourself with setx):
  TELEGRAM_BOT_TOKEN   from @BotFather
  TELEGRAM_CHAT_ID     from --telegram-setup
"""
import argparse
import csv
import datetime as dt
import json
import math
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

from ib_async import IB, ExecutionFilter

import bots

HOST, PORT = "127.0.0.1", 4002     # paper port only
CLIENT_ID = 9                      # 7 = trader_ibkr, 8 = intraday_momentum
NY = ZoneInfo("America/New_York")
HERE = Path(__file__).resolve().parent
UNSET = 1e300                      # IBKR uses ~1.8e308 for "no value"


def money(x):
    return f"{'+' if x > 0 else '-' if x < 0 else ''}${abs(x):,.2f}"


def env(name):
    """Read a variable saved with setx (scheduled tasks may not see a fresh environment)."""
    value = (os.environ.get(name) or "").strip()
    if not value and os.name == "nt":
        value = _user_env(name)
    return value


def _user_env(name):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return str(winreg.QueryValueEx(k, name)[0]).strip()
    except OSError:
        return ""


def telegram_api(method, params):
    token = env("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set (setx TELEGRAM_BOT_TOKEN <token>)")
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=data)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:      # don't let the token-bearing URL reach the logs
        body = e.read().decode(errors="replace")[:200]
        raise RuntimeError(f"Telegram {method} failed: HTTP {e.code} {body}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"Telegram {method} failed: {e.reason}") from None


def telegram_send(text):
    chat = env("TELEGRAM_CHAT_ID")
    if not chat:
        raise RuntimeError("TELEGRAM_CHAT_ID is not set (run: python daily_report.py --telegram-setup)")
    res = telegram_api("sendMessage", {"chat_id": chat, "text": text[:4000]})
    if not res.get("ok"):
        raise RuntimeError(f"Telegram refused the message: {res.get('description')}")


def telegram_setup():
    res = telegram_api("getUpdates", {})
    chats = {}
    for u in res.get("result", []):
        m = u.get("message") or u.get("channel_post") or {}
        c = m.get("chat") or {}
        if "id" in c:
            chats[c["id"]] = c.get("username") or c.get("title") or c.get("first_name") or ""
    if not chats:
        print("No messages found. Open your bot in Telegram, send it any message (e.g. 'hi'), then run this again.")
        return 1
    for cid, name in chats.items():
        print(f"chat id {cid}  ({name})")
    print("Save it with:  setx TELEGRAM_CHAT_ID <chat id>")
    return 0


def prev_equity(today):
    """Last saved equity before today, from equity_log.csv (written by trader_ibkr.py)."""
    path = HERE / "equity_log.csv"
    if not path.exists():
        return None
    with path.open(newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("date", "") < today.isoformat()]
    try:
        return float(rows[-1]["equity"]) if rows else None
    except (KeyError, ValueError):
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--telegram", action="store_true", help="also send the full report to Telegram")
    ap.add_argument("--telegram-setup", action="store_true", help="print the chat id of whoever messaged the bot")
    args = ap.parse_args()

    if args.telegram_setup:
        try:
            return telegram_setup()
        except RuntimeError as e:
            print(e)
            return 2

    lines = []
    code = build_report(lines, args.full or args.telegram)
    text = "\n".join(lines)
    print(text)
    if args.telegram:
        try:
            telegram_send(text)
            print("Sent to Telegram.")
        except RuntimeError as e:
            print(e)
            return 2
    return code


def bot_prev_equity(name, today):
    """The bot's equity at the end of the previous trading day (its equity log), else its capital."""
    path = HERE / bots.BOTS[name]["equity_log"]
    if path.exists():
        with path.open(newline="", encoding="utf-8") as f:
            rows = [r for r in csv.DictReader(f) if r.get("date", "") < today.isoformat()]
        try:
            if rows:
                return float(rows[-1]["equity"])
        except (KeyError, ValueError):
            pass
    return bots.BOTS[name]["capital"]


def pct(x):
    return f"{x * 100:+.2f}%"


def build_report(out, full):
    """Append the report lines to `out`. Returns 0 on success, 1 if the account could not be read."""
    print = out.append                       # collect lines instead of printing them

    ib = IB()
    try:
        ib.connect(HOST, PORT, clientId=CLIENT_ID, timeout=20, readonly=True)
    except Exception as e:
        print(f"Tradebot report failed: could not reach IB Gateway on port {PORT} ({e}). Is it open and logged in?")
        return 1
    try:
        accounts = ib.managedAccounts()
        if not accounts or not accounts[0].startswith("DU"):
            print(f"Tradebot report: account {accounts} is not a paper account - stopping.")
            return 1
        account = accounts[0]
        today = dt.datetime.now(NY).date()
        if BY_BOT:
            return bot_report(ib, account, today, print, full)

        # ---- today's fills
        fills = [f for f in ib.reqExecutions(ExecutionFilter())
                 if f.execution.time.astimezone(NY).date() == today and f.contract.secType == "STK"]
        by_sym = {}
        for f in fills:
            e = f.execution
            side = "BOT" if e.side == "BOT" else "SLD"
            d = by_sym.setdefault((f.contract.symbol, side), {"qty": 0.0, "cost": 0.0, "pnl": 0.0, "comm": 0.0})
            d["qty"] += e.shares
            d["cost"] += e.shares * e.price
            cr = f.commissionReport
            if cr and cr.realizedPNL and abs(cr.realizedPNL) < UNSET:
                d["pnl"] += cr.realizedPNL
            if cr and cr.commission and abs(cr.commission) < UNSET:
                d["comm"] += cr.commission
        bought = [f"{s} {d['qty']:g}@{d['cost'] / d['qty']:.2f}" for (s, side), d in by_sym.items() if side == "BOT"]
        sold = [f"{s} {d['qty']:g}@{d['cost'] / d['qty']:.2f} ({money(d['pnl'])})"
                for (s, side), d in by_sym.items() if side == "SLD"]
        realized = sum(d["pnl"] for d in by_sym.values())

        # ---- open positions
        port = [i for i in ib.portfolio(account) if i.position and i.contract.secType == "STK"]
        unreal = sum(float(i.unrealizedPNL or 0) for i in port if abs(float(i.unrealizedPNL or 0)) < UNSET)
        held = [f"{i.contract.symbol} {i.position:g} ({money(float(i.unrealizedPNL or 0))})" for i in port]

        # ---- account
        summary = {v.tag: v.value for v in ib.accountSummary(account)
                   if v.tag in ("NetLiquidation", "TotalCashValue")}
        equity = float(summary.get("NetLiquidation", "nan"))
        day_pnl = None
        pnl = ib.reqPnL(account)
        ib.sleep(3)
        if pnl.dailyPnL is not None and not math.isnan(pnl.dailyPnL) and abs(pnl.dailyPnL) < UNSET:
            day_pnl = pnl.dailyPnL
        ib.cancelPnL(account)
        if day_pnl is None:
            prev = prev_equity(today)
            if prev:
                day_pnl = equity - prev

        # ---- message
        parts = [f"Tradebot {today:%a %d %b}"]
        parts.append("Bought: " + (", ".join(bought) if bought else "none"))
        parts.append("Sold: " + (", ".join(sold) if sold else "none"))
        parts.append("Holding: " + (", ".join(held) if held else "none"))
        day_txt = f"{money(day_pnl)} today ({day_pnl / (equity - day_pnl) * 100:+.2f}%)" if day_pnl is not None else "day P&L n/a"
        parts.append(f"Account ${equity:,.2f}, {day_txt}; realized {money(realized)}, open {money(unreal)}")
        print(("\n" if full else " | ").join(parts))

        if full:
            print("")
            for (s, side), d in sorted(by_sym.items()):
                print(f"  {side} {s}: {d['qty']:g} sh avg {d['cost'] / d['qty']:.2f}, "
                      f"realized {money(d['pnl'])}, commission ${d['comm']:.2f}")
            for i in port:
                print(f"  HOLD {i.contract.symbol}: {i.position:g} sh avg {i.averageCost:.2f}, "
                      f"now {i.marketPrice:.2f}, unrealized {money(float(i.unrealizedPNL or 0))}")
            print(f"  Cash ${float(summary.get('TotalCashValue', 0)):,.2f}")
        return 0
    finally:
        ib.disconnect()


def trade_lines(fills):
    """One line per stock, in the order it was first traded today, e.g.
    'MAS: bought 2 at 87.81; sold 2 at 89.00 (+$2.38)'. Several fills on one side are combined
    into total shares at their average price."""
    by_sym = {}
    for r in fills:
        side = by_sym.setdefault(r["symbol"], {}).setdefault(r["side"], {"qty": 0.0, "cost": 0.0, "pnl": 0.0})
        qty = float(r["shares"])
        side["qty"] += qty
        side["cost"] += qty * float(r["price"])
        side["pnl"] += float(r.get("pnl") or 0)
    lines = []
    for sym, sides in by_sym.items():
        parts = []
        if "BUY" in sides:
            b = sides["BUY"]
            parts.append(f"bought {b['qty']:g} at {b['cost'] / b['qty']:.2f}")
        if "SELL" in sides:
            s = sides["SELL"]
            parts.append(f"sold {s['qty']:g} at {s['cost'] / s['qty']:.2f} ({money(s['pnl'])})")
        lines.append(f"{sym}: " + "; ".join(parts))
    return lines


def benchmarks(starts):
    """{start date: {"SPY": return, "RSP": return}} from the close before the start to the latest
    close: what simply holding the index would have made over the same days."""
    out = {}
    try:
        import yfinance as yf
        px = yf.download(["SPY", "RSP"], period="1y", interval="1d", auto_adjust=True, progress=False)["Close"]
        px.index = px.index.tz_localize(None)
        for start in set(starts):
            before = px[px.index < start]
            if len(before):
                out[start] = {k: float(px[k].iloc[-1] / before[k].iloc[-1] - 1) for k in ("SPY", "RSP")}
    except Exception:       # noqa: BLE001 - the report never fails because of the benchmark
        pass
    return out


def bot_report(ib, account, today, print, full):
    """One section per bot (its own $100k book, from fills_ledger.csv)."""
    # read-only: the 5-minute runner owns the ledger file, so the report never writes it
    ledger = bots.sync_ledger(ib, dry_run=True, log=lambda m: None)
    prices = bots.account_prices(ib, account)
    print(f"Tradebot {today:%a %d %b}")
    bench = benchmarks([cfg.get("start") for cfg in bots.BOTS.values() if cfg.get("start")])
    for name, cfg in bots.BOTS.items():
        book = bots.Book(name, ledger)
        today_fills = [r for r in book.fills
                       if dt.datetime.fromisoformat(r["time"]).astimezone(NY).date() == today]
        trades = trade_lines(today_fills)
        realized_today = sum(r.get("pnl", 0) for r in today_fills if r["side"] == "SELL")
        held = [f"{s} {q:g} ({money((prices.get(s, book.avg[s]) - book.avg[s]) * q)})"
                for s, q in book.positions().items()]
        equity = book.equity(prices)
        prev = bot_prev_equity(name, today)
        total = equity / book.capital - 1

        print("")
        print(f"{cfg['label']}: ${equity:,.2f}, {money(equity - prev)} today ({pct(equity / prev - 1)}), "
              f"{pct(total)} since start")
        b = bench.get(cfg.get("start"))
        if b and cfg["start"] < today.isoformat():
            beat = total - b["SPY"]
            print(f"  vs just holding the index since {cfg['start'][8:]}/{cfg['start'][5:7]}: SPY {pct(b['SPY'])}, "
                  f"RSP {pct(b['RSP'])} -> {'ahead' if beat >= 0 else 'behind'} of SPY by {abs(beat) * 100:.2f} points")
        if trades:
            for line in trades:
                print("  " + line)
            if any(r["side"] == "SELL" for r in today_fills):
                print(f"  Realized today: {money(realized_today)}")
            try:        # paper fills use 15-minute-old prices: show the honest intraday number too
                import signal_pnl
                line = signal_pnl.report_line(signal_pnl.round_trips(today.isoformat(), name))
                if line:
                    print(line)
            except Exception as e:
                print(f"  (intraday P&L at the prices seen not available: {e})")
        else:
            print("  No trades today")
        print("  Holding: " + (", ".join(held) if held else "none"))
        if full:
            print(f"  Cash ${book.cash:,.2f}, realized since start {money(book.realized)}, "
                  f"open {money(book.unrealized(prices))}, commissions ${book.commissions:,.2f}")

    print("")
    summary = {v.tag: v.value for v in ib.accountSummary(account) if v.tag == "NetLiquidation"}
    if "NetLiquidation" in summary:
        print(f"Whole paper account: ${float(summary['NetLiquidation']):,.2f}")
    problems = bots.reconcile(ib, account, ledger)
    if problems:
        print("WARNING - books don't match IBKR: " + "; ".join(problems))
    return 0


BY_BOT = True        # False = the old single-account report


if __name__ == "__main__":
    sys.exit(main())
