"""tournament.py - several strategies compete on real prices; fixed rules decide which ones trade.

Each strategy is a file in strategies/ (see strategies/dip_in_leader.py for the format). Every
strategy keeps its own VIRTUAL $100,000 book, filled at the official closing price (+0.1% costs per
side): an honest record at the prices a real-time account would get. Fixed rules (LIMITS below,
yours to change - the lab and the critic can't) move strategies between:
  virtual  tracked only, no orders
  live     also places real paper orders from the "lab" book (bots.py), market-on-close
  off      no longer tracked (a changed version can come back under a new name)
Promotions to live need the critic's approval (Claude, in the nightly lab session); demotions and
switch-offs apply at once.

Commands:
  day        ~15 minutes before the US close (task PaperTraderTournament): signals and exits for
             every strategy at near-close prices; virtual orders recorded, live ones sent as MOC
  settle     night: fill the day's virtual orders at the official close, update the books
  decide     night: apply the fixed rules -> lessons/tournament/pending.json
  apply      after the critic: carry out the moves (promotions only if the critic approved them)
  scoreboard print the table (also written to lessons/tournament/scoreboard.md)
  check      check every strategy file and print problems
Record: tournament_data/ (state.json, trades.csv, pending.json; Claude can read, not edit).
lessons/tournament/: scoreboard.md and pending.json copies, and the critic's critic-<date>.json
({"approved": [names], "vetoed": [names], "notes": "..."}).
"""
import argparse
import ast
import csv
import datetime as dt
import importlib.util
import json
import math
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

HERE = Path(__file__).resolve().parent
STRAT_DIR = HERE / "strategies"
# The record lives outside lessons/ so the nightly Claude sessions (which may edit lessons/) can
# read it but never change it. lessons/tournament/ gets copies to read plus the critic's verdicts.
TDIR = HERE / "tournament_data"
PUBLIC = HERE / "lessons" / "tournament"
STATE = TDIR / "state.json"
TRADES = TDIR / "trades.csv"
PENDING = TDIR / "pending.json"
NY = ZoneInfo("America/New_York")
TRADE_COLS = ["strategy", "symbol", "shares", "date_in", "entry", "date_out", "exit", "pnl",
              "pnl_pct", "days", "why_in", "why_out", "live"]

BOOK = 100_000.0          # each strategy's virtual book
COST = 0.001              # per side, on top of the closing price (spread + commissions)

# Fixed limits: the user's decisions. The lab and the critic never change them.
LIMITS = {
    "max_live": 3,                 # strategies trading real paper orders at once
    "live_alloc": 30_000.0,        # most of the lab book one live strategy can use
    "max_position": 6_000.0,       # most in one stock (real orders)
    "promote_min_trades": 20,      # closed virtual trades before it can go live...
    "promote_min_days": 30,        # ...and days in the tournament
    "promote_min_avg_pct": 0.3,    # average trade after costs, %
    "max_drawdown_pct": 15.0,      # virtual book drawdown that blocks promotion / demotes
    "demote_window": 20,           # live: average of the last N trades below 0 -> back to virtual
    "off_min_trades": 40,          # virtual: this many trades with an average below 0 -> off
}
CLIENT_ID = 19
REF = "lab-"
PAPER_PORT = 4002


# ---------------------------------------------------------------- strategies
def code_problems(path):
    """Strategy files may only compute: same rules as the nightly-improve gate."""
    from improve_gate import ALLOWED_IMPORTS, FILE_ATTRS, FORBIDDEN_NAMES
    try:
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    except SyntaxError as e:
        return [f"syntax error: {e}"]
    probs = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            probs += [f"import {a.name} is not allowed" for a in node.names
                      if a.name.split(".")[0] not in ALLOWED_IMPORTS]
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] not in ALLOWED_IMPORTS:
                probs.append(f"from {node.module} import is not allowed")
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            probs.append(f"'{node.id}' is not allowed")
        elif isinstance(node, ast.Attribute) and (node.attr.startswith("__") or node.attr in FILE_ATTRS):
            probs.append(f"'.{node.attr}' is not allowed")
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            probs.append("global/nonlocal is not allowed")
    names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    if "signals" not in names:
        probs.append("missing function signals(px, universe)")
    if not any(isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "META" for t in n.targets)
               for n in tree.body):
        probs.append("missing META")
    return probs


def load_strategies(log=print):
    """{name: module} for every valid strategy file."""
    out = {}
    for f in sorted(STRAT_DIR.glob("*.py")):
        if f.name.startswith("_"):
            continue
        probs = code_problems(f)
        if not probs:
            try:
                spec = importlib.util.spec_from_file_location(f"strategies.{f.stem}", f)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                m = mod.META
                name = str(m.get("name", ""))
                if name != f.stem:
                    probs.append(f"META name '{name}' must equal the file name '{f.stem}'")
                if not (isinstance(m.get("hold_days"), int) and 1 <= m["hold_days"] <= 120):
                    probs.append("META hold_days must be a whole number 1-120")
                if not (isinstance(m.get("max_positions"), int) and 1 <= m["max_positions"] <= 20):
                    probs.append("META max_positions must be 1-20")
                if not (isinstance(m.get("stop_atr", 0), (int, float)) and 0 <= m.get("stop_atr", 0) <= 10):
                    probs.append("META stop_atr must be 0 (no stop) to 10")
            except Exception as e:      # noqa: BLE001 - a broken strategy must not stop the others
                probs.append(f"failed to load: {e}")
        if probs:
            log(f"strategy {f.name} skipped: {'; '.join(probs)}")
            continue
        out[f.stem] = mod
    return out


# ---------------------------------------------------------------- data
def load_px():
    return pd.read_pickle(HERE / "lessons" / "market" / "daily_prices.pkl")


def universe():
    df = pd.read_csv(HERE / "lessons" / "market" / "sp500.csv")
    return [str(s).replace(".", "-") for s in df["Symbol"]]


def with_today(px, symbols, today):
    """Add today's prices so far (Yahoo, near the close) as the last row."""
    import yfinance as yf
    raw = yf.download(symbols, period="5d", interval="1d", group_by="column", auto_adjust=False,
                      progress=False, threads=True)
    if raw is None or raw.empty:
        raise RuntimeError("Yahoo returned no prices for today")
    raw.index = pd.to_datetime(raw.index).tz_localize(None).normalize()
    day = pd.Timestamp(today)
    if day not in raw.index:
        raise RuntimeError(f"Yahoo has no row for {today} yet")
    out = {}
    for k in ("Open", "High", "Low", "Close", "Volume"):
        base = px[k][px[k].index < day]
        row = raw[k].loc[[day]].reindex(columns=base.columns)
        out[k] = pd.concat([base, row])
    return out


def atr20(px, sym):
    h, l, c = px["High"][sym], px["Low"][sym], px["Close"][sym]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    v = tr.iloc[-20:].mean()
    return float(v) if v == v else None


# ---------------------------------------------------------------- state
def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"strategies": {}, "pending": [], "last_day": None}


def save_state(state):
    TDIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    tmp.replace(STATE)


def register(state, strategies, today, log=print):
    for name in strategies:
        if name not in state["strategies"]:
            state["strategies"][name] = {"status": "virtual", "joined": today, "since": today,
                                         "cash": BOOK, "positions": {}, "peak": BOOK,
                                         "max_dd_pct": 0.0, "history": [f"{today} joined (virtual)"]}
            log(f"{name}: joined the tournament (virtual)")


def read_trades():
    if not TRADES.exists():
        return []
    with TRADES.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def add_trade(row):
    TDIR.mkdir(parents=True, exist_ok=True)
    new = not TRADES.exists()
    with TRADES.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=TRADE_COLS)
        if new:
            w.writeheader()
        w.writerow(row)


def book_equity(s, closes):
    return s["cash"] + sum(p["shares"] * float(closes.get(sym, p["entry"]) or p["entry"])
                           for sym, p in s["positions"].items())


# ---------------------------------------------------------------- day (near the close)
def minutes_to_close(now):
    import pandas_market_calendars as mcal
    sched = mcal.get_calendar("NYSE").schedule(now.date(), now.date())
    if sched.empty:
        return None
    close = sched.iloc[0]["market_close"].to_pydatetime().astimezone(NY)
    return (close - now).total_seconds() / 60


def cmd_day(force=False, dry=False):
    now = dt.datetime.now(NY)
    today = now.date().isoformat()
    if not force:
        left = minutes_to_close(now)
        if left is None or not 12 <= left <= 25:
            print(f"Not 12-25 minutes before the US close ({'closed today' if left is None else f'{left:.0f} min'}). Nothing to do.")
            return 0
    state = load_state()
    if state.get("last_day") == today and not force:
        print(f"Already ran today ({today}).")
        return 0
    strategies = load_strategies()
    register(state, strategies, today)
    uni = universe()
    px = with_today(load_px(), sorted(set(uni) | {"SPY"}), today)
    closes = px["Close"].iloc[-1]
    recent = {(t["strategy"], t["symbol"]): t["date_in"] for t in read_trades()}
    actions = []
    for name, mod in strategies.items():
        s = state["strategies"][name]
        if s["status"] == "off":
            continue
        m = mod.META
        # exits: time limit or a close below the stop
        for sym, p in s["positions"].items():
            price = float(closes.get(sym, float("nan")))
            if price != price:
                continue
            held = int((px["Close"].index > pd.Timestamp(p["date_in"])).sum())
            why = None
            if held >= m["hold_days"]:
                why = f"held {held} days"
            elif p.get("stop") and price <= p["stop"]:
                why = f"closed below the stop {p['stop']:.2f}"
            if why:
                actions.append({"date": today, "strategy": name, "side": "SELL", "symbol": sym,
                                "seen": price, "why": why, "live": s["status"] == "live"})
        # entries: best signals for the free slots
        free = m["max_positions"] - len(s["positions"])
        if free <= 0:
            continue
        try:
            sigs = mod.signals(px, uni)
        except Exception as e:      # noqa: BLE001
            print(f"{name}: signals() failed: {e}")
            continue
        for sym, score, why in sigs:
            if free <= 0:
                break
            if sym in s["positions"]:
                continue
            last_in = recent.get((name, sym))
            if last_in and int((px["Close"].index > pd.Timestamp(last_in)).sum()) < m["hold_days"]:
                continue        # one trade per stock per holding period
            price = float(closes.get(sym, float("nan")))
            if not price or price != price:
                continue
            actions.append({"date": today, "strategy": name, "side": "BUY", "symbol": sym,
                            "seen": price, "why": why, "atr": atr20(px, sym),
                            "slots": m["max_positions"], "stop_atr": m.get("stop_atr", 0),
                            "live": s["status"] == "live"})
            free -= 1
    for a in actions:
        print(f"{a['strategy']}: {a['side']} {a['symbol']} near {a['seen']:.2f}"
              f"{' (LIVE)' if a['live'] else ''} - {a['why']}")
    if not actions:
        print("No signals or exits today.")
    if dry:
        return 0
    state["pending"] = [a for a in state.get("pending", []) if a["date"] != today] + actions
    state["last_day"] = today
    save_state(state)
    live = [a for a in actions if a["live"]]
    if live:
        place_live(live, today)
    if live or any(s["status"] == "live" for s in state["strategies"].values()):
        log_lab_equity(today)
    return 0


def connect():
    from ib_async import IB
    ib = IB()
    ib.connect("127.0.0.1", PAPER_PORT, clientId=CLIENT_ID, timeout=20)
    accounts = ib.managedAccounts()
    if not accounts or not all(a.startswith("DU") for a in accounts):
        ib.disconnect()
        sys.exit(f"Accounts {accounts} are not paper accounts (must start with DU). Refusing to run.")
    return ib, accounts[0]


def place_live(actions, today):
    """Market-on-close paper orders for the live strategies, from the lab book (bots.py)."""
    import bots
    from ib_async import Order, Stock
    ib, account = connect()
    try:
        ledger = bots.sync_ledger(ib, dry_run=True, log=lambda m: None)
        book = bots.Book("lab", ledger)
        taken = {p.contract.symbol for p in ib.positions(account) if p.position} | \
                {t.contract.symbol for t in ib.openTrades() if not t.isDone()}
        invested = sum(q * book.avg.get(s, 0) for s, q in book.positions().items())
        cap = LIMITS["max_live"] * LIMITS["live_alloc"]
        for a in actions:
            sym_ib = a["symbol"].replace("-", " ")
            code = a["strategy"][:12]
            if a["side"] == "SELL":
                # only the shares this strategy's own orders bought
                own = [r for r in ledger if r["bot"] == "lab" and r["symbol"] == sym_ib
                       and r["order_ref"].startswith(f"{REF}{code}-")]
                qty = sum(float(r["shares"]) * (1 if r["side"] == "BUY" else -1) for r in own)
                qty = min(qty, book.positions().get(sym_ib, 0))
                if qty <= 0:
                    print(f"{a['symbol']}: live exit but the lab book holds none of {a['strategy']}'s - skipped")
                    continue
                ref = f"{REF}{code}-x-{sym_ib}"
            else:
                if sym_ib in taken:
                    print(f"{a['symbol']}: held or ordered by another bot - live buy skipped")
                    continue
                per = min(LIMITS["max_position"], LIMITS["live_alloc"] / max(1, a.get("slots", 10)))
                qty = math.floor(per / a["seen"])
                if qty < 1 or invested + qty * a["seen"] > cap:
                    print(f"{a['symbol']}: no room in the lab book - live buy skipped")
                    continue
                invested += qty * a["seen"]
                ref = f"{REF}{code}-{today}-{sym_ib}"
            contract = Stock(sym_ib, "SMART", "USD")
            if not ib.qualifyContracts(contract):
                print(f"{a['symbol']}: unknown at IBKR - skipped")
                continue
            o = Order(action=a["side"], totalQuantity=qty, orderType="MOC", tif="DAY",
                      account=account, orderRef=ref)
            t = ib.placeOrder(contract, o)
            for _ in range(10):
                ib.sleep(1)
                if t.orderStatus.status in ("PreSubmitted", "Submitted", "Filled"):
                    break
            print(f"{a['symbol']}: LIVE {a['side']} {qty} market-on-close ({ref}) - {t.orderStatus.status}")
    finally:
        ib.disconnect()


def log_lab_equity(today):
    """The lab book's equity for the daily report (equity_log_lab.csv), like the other bots."""
    import bots
    ib, account = connect()
    try:
        ledger = bots.sync_ledger(ib, dry_run=True, log=lambda m: None)
        book = bots.Book("lab", ledger)
        eq = book.equity(bots.account_prices(ib, account))
    finally:
        ib.disconnect()
    path = HERE / bots.BOTS["lab"]["equity_log"]
    rows = []
    if path.exists():
        with path.open(newline="", encoding="utf-8") as f:
            rows = [r for r in csv.DictReader(f) if r["date"] != today]
    rows.append({"date": today, "equity": f"{eq:.2f}", "cash": f"{book.cash:.2f}",
                 "positions": len(book.positions())})
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["date", "equity", "cash", "positions"])
        w.writeheader()
        w.writerows(rows)


# ---------------------------------------------------------------- night
def cmd_settle():
    state = load_state()
    register(state, load_strategies(), dt.date.today().isoformat())
    px = load_px()
    close = px["Close"]
    left = []
    for a in state.get("pending", []):
        day = pd.Timestamp(a["date"])
        if day not in close.index or a["symbol"] not in close.columns or close.loc[day, a["symbol"]] != close.loc[day, a["symbol"]]:
            if (pd.Timestamp.now() - day).days <= 4:
                left.append(a)              # the close isn't in the data yet
            else:
                print(f"{a['strategy']}: {a['side']} {a['symbol']} {a['date']} dropped (no closing price)")
            continue
        c = float(close.loc[day, a["symbol"]])
        s = state["strategies"].get(a["strategy"])
        if not s:
            continue
        if a["side"] == "BUY":
            closes = close.loc[day]
            slot = book_equity(s, closes) / max(1, a.get("slots", 10))
            price = c * (1 + COST)
            spend = min(slot, s["cash"])
            if spend < 100 or a["symbol"] in s["positions"]:
                continue
            stop = c - a["atr"] * a["stop_atr"] if a.get("atr") and a.get("stop_atr") else None
            s["positions"][a["symbol"]] = {"date_in": a["date"], "entry": price, "shares": spend / price,
                                           "stop": stop, "why": a["why"], "live": a["live"]}
            s["cash"] -= spend
            print(f"{a['strategy']}: bought {a['symbol']} at {c:.2f} (close)")
        else:
            p = s["positions"].pop(a["symbol"], None)
            if not p:
                continue
            price = c * (1 - COST)
            s["cash"] += p["shares"] * price
            pnl = p["shares"] * (price - p["entry"])
            days = int(((close.index > pd.Timestamp(p["date_in"])) & (close.index <= day)).sum())
            add_trade({"strategy": a["strategy"], "symbol": a["symbol"], "shares": f"{p['shares']:.4f}",
                       "date_in": p["date_in"], "entry": f"{p['entry']:.4f}", "date_out": a["date"],
                       "exit": f"{price:.4f}", "pnl": f"{pnl:.2f}",
                       "pnl_pct": f"{(price / p['entry'] - 1) * 100:.3f}", "days": days,
                       "why_in": p["why"], "why_out": a["why"], "live": a["live"] or p.get("live", False)})
            print(f"{a['strategy']}: sold {a['symbol']} at {c:.2f} (close), {pnl:+.2f}")
    state["pending"] = left
    last = close.iloc[-1]
    for s in state["strategies"].values():
        eq = book_equity(s, last)
        s["peak"] = max(s.get("peak", BOOK), eq)
        s["max_dd_pct"] = max(s.get("max_dd_pct", 0.0), (1 - eq / s["peak"]) * 100)
        s["equity"] = round(eq, 2)
    save_state(state)
    write_scoreboard(state)
    return 0


def stats(name, s, trades):
    t = [x for x in trades if x["strategy"] == name]
    pct = [float(x["pnl_pct"]) for x in t]
    return {"trades": len(t), "win_pct": round(100 * sum(p > 0 for p in pct) / len(pct)) if pct else 0,
            "avg_pct": sum(pct) / len(pct) if pct else 0.0,
            "last_avg_pct": (sum(pct[-LIMITS["demote_window"]:]) / len(pct[-LIMITS["demote_window"]:])) if pct else 0.0,
            "pnl": sum(float(x["pnl"]) for x in t), "days": (dt.date.today() - dt.date.fromisoformat(s["joined"])).days,
            "open": len(s["positions"]), "equity": s.get("equity", BOOK), "max_dd_pct": s.get("max_dd_pct", 0.0)}


def cmd_decide():
    state, trades = load_state(), read_trades()
    today = dt.date.today().isoformat()
    moves = []
    live = [n for n, s in state["strategies"].items() if s["status"] == "live"]
    ready = []
    for name, s in state["strategies"].items():
        st = stats(name, s, trades)
        ev = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in st.items()}
        if s["status"] == "live":
            if st["trades"] >= LIMITS["demote_window"] and st["last_avg_pct"] < 0:
                moves.append({"strategy": name, "from": "live", "to": "virtual", "evidence": ev,
                              "why": f"last {LIMITS['demote_window']} trades averaged {st['last_avg_pct']:+.2f}%"})
            elif st["max_dd_pct"] > LIMITS["max_drawdown_pct"]:
                moves.append({"strategy": name, "from": "live", "to": "virtual", "evidence": ev,
                              "why": f"drawdown {st['max_dd_pct']:.1f}% > {LIMITS['max_drawdown_pct']}%"})
        elif s["status"] == "virtual":
            if st["trades"] >= LIMITS["off_min_trades"] and st["avg_pct"] < 0:
                moves.append({"strategy": name, "from": "virtual", "to": "off", "evidence": ev,
                              "why": f"{st['trades']} trades averaging {st['avg_pct']:+.2f}%"})
            elif (st["trades"] >= LIMITS["promote_min_trades"] and st["days"] >= LIMITS["promote_min_days"]
                  and st["avg_pct"] >= LIMITS["promote_min_avg_pct"] and st["pnl"] > 0
                  and st["max_dd_pct"] <= LIMITS["max_drawdown_pct"]):
                ready.append((st["avg_pct"], name, ev))
    room = LIMITS["max_live"] - len(live) + sum(m["to"] != "live" and m["from"] == "live" for m in moves)
    for avg, name, ev in sorted(ready, reverse=True)[:max(0, room)]:
        moves.append({"strategy": name, "from": "virtual", "to": "live", "evidence": ev,
                      "why": f"{ev['trades']} trades averaging {avg:+.2f}% after costs, "
                             f"drawdown {ev['max_dd_pct']:.1f}%"})
    TDIR.mkdir(parents=True, exist_ok=True)
    PUBLIC.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"date": today, "moves": moves, "limits": LIMITS}, indent=1)
    PENDING.write_text(text, encoding="utf-8")
    (PUBLIC / "pending.json").write_text(text, encoding="utf-8")      # copy for the critic to read
    print(f"{len(moves)} proposed move(s)" + "".join(f"\n  {m['strategy']}: {m['from']} -> {m['to']} ({m['why']})" for m in moves))
    return 0


def cmd_apply():
    if not PENDING.exists():
        print("Nothing to apply.")
        return 0
    p = json.loads(PENDING.read_text(encoding="utf-8"))
    critic_file = PUBLIC / f"critic-{p['date']}.json"
    try:
        critic = json.loads(critic_file.read_text(encoding="utf-8")) if critic_file.exists() else None
    except ValueError:
        critic = None                   # unreadable verdict = no approval
    approved = set((critic or {}).get("approved", []))
    state = load_state()
    done = []
    for m in p["moves"]:
        s = state["strategies"].get(m["strategy"])
        if not s or s["status"] != m["from"]:
            continue
        if m["to"] == "live" and m["strategy"] not in approved:
            done.append(f"{m['strategy']}: promotion to live NOT applied "
                        f"({'critic did not run' if critic is None else 'critic did not approve'})")
            continue
        s["status"], s["since"] = m["to"], p["date"]
        s["history"].append(f"{p['date']} {m['from']} -> {m['to']}: {m['why']}")
        done.append(f"{m['strategy']}: {m['from']} -> {m['to']} ({m['why']})")
    save_state(state)
    PENDING.unlink()
    (PUBLIC / "pending.json").unlink(missing_ok=True)
    print("\n".join(done) if done else "No changes.")
    write_scoreboard(state)
    return 0


def write_scoreboard(state=None):
    state = state or load_state()
    trades = read_trades()
    lines = ["| strategy | status | since | trades | win | avg/trade | P&L | book | max dd | open |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for name, s in sorted(state["strategies"].items(), key=lambda kv: kv[1]["status"]):
        st = stats(name, s, trades)
        lines.append(f"| {name} | {s['status']} | {s['since']} | {st['trades']} | {st['win_pct']}% | "
                     f"{st['avg_pct']:+.2f}% | {st['pnl']:+,.0f} | {st['equity']:,.0f} | "
                     f"{st['max_dd_pct']:.1f}% | {st['open']} |")
    text = ("# Strategy tournament\n\nVirtual books of $100,000 each, filled at the official close "
            "+0.1% costs per side.\n\n" + "\n".join(lines) + "\n")
    PUBLIC.mkdir(parents=True, exist_ok=True)
    (PUBLIC / "scoreboard.md").write_text(text, encoding="utf-8")
    return text


def cmd_short():
    """One line per strategy, for Telegram."""
    state, trades = load_state(), read_trades()
    out = []
    for name, s in state["strategies"].items():
        st = stats(name, s, trades)
        out.append(f"{name} ({s['status']}): {st['trades']} trades, avg {st['avg_pct']:+.2f}%, "
                   f"P&L {st['pnl']:+,.0f}, {st['open']} open")
    print("Tournament: " + ("; ".join(out) if out else "no strategies yet"))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["day", "settle", "decide", "apply", "scoreboard", "short", "check"])
    ap.add_argument("--force", action="store_true", help="day: run outside the time window")
    ap.add_argument("--dry", action="store_true", help="day: show signals, record nothing, no orders")
    a = ap.parse_args()
    if a.cmd == "day":
        return cmd_day(a.force, a.dry)
    if a.cmd == "settle":
        return cmd_settle()
    if a.cmd == "decide":
        return cmd_decide()
    if a.cmd == "apply":
        return cmd_apply()
    if a.cmd == "short":
        return cmd_short()
    if a.cmd == "check":
        s = load_strategies()
        print(f"{len(s)} valid: {', '.join(s) or 'none'}")
        return 0
    print(write_scoreboard())
    return 0


if __name__ == "__main__":
    sys.exit(main())
