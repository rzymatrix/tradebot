"""tournament.py - several strategies compete on real prices; fixed rules decide which ones trade.

Each strategy is a file in strategies/ (see strategies/dip_in_leader.py for the format). Every
strategy keeps its own VIRTUAL $100,000 book, filled at the official closing price (+0.1% costs per
side): an honest record at the prices a real-time account would get. Fixed rules (LIMITS below,
yours to change - the lab and the critic can't) move strategies between:
  virtual  tracked only, no orders
  live     also places real paper orders from the "lab" book (bots.py), market-on-close
  off      no longer tracked (a changed version can come back under a new name)
  assigned trades a bot's own swing money (bots.py "swing_entries"; your decision): dip_in_leader
           trades the risky book. Bad results -> "paused" (no new buys) without the critic;
           resuming needs the same evidence as a promotion and the critic's approval.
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
    # Every trade is judged by its return minus SPY's over the same days ("excess"), so a rising
    # market doesn't promote everything, and by a t-statistic (average / standard error), because
    # one swing trade varies by 5-8%: an average over 20 trades alone is close to a coin flip.
    "promote_min_avg_pct": 0.3,    # average excess per trade after costs, %
    "promote_min_t": 2.0,          # ...and its t-statistic (09 Dec review)
    "max_drawdown_pct": 15.0,      # virtual book drawdown that blocks promotion / demotes
    "demote_window": 40,           # live/assigned: the last N trades' excess average below 0...
    "demote_max_t": -1.0,          # ...with t at or below this -> back to virtual / paused
    "off_min_trades": 40,          # virtual: this many trades, excess below 0 with t <= demote_max_t -> off
}
# Minutes before the exchange close in which the near-close run acts (once a day). NYSE stops
# taking market-on-close orders 10 minutes before the close, so even the latest start (18 min)
# leaves room for a slow run. The task starts every 10 minutes from 19:20 to 22:50 Kyiv and the
# exchange calendar picks the run, so half days (13:00 close) and clock-change weeks work too.
WINDOW = (18, 35)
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
        s = state["strategies"].get(name)
        book = assigned_book(name)
        if s and book and s["status"] == "virtual" and not s.get("was_paused"):
            s["status"], s["since"] = "assigned", today
            s["history"].append(f"{today} assigned to the {book} book (your decision in bots.py)")
            log(f"{name}: now trades the {book} book's swing money")
        if name not in state["strategies"]:
            state["strategies"][name] = {"status": "virtual", "joined": today, "since": today,
                                         "cash": BOOK, "positions": {}, "peak": BOOK,
                                         "max_dd_pct": 0.0, "history": [f"{today} joined (virtual)"]}
            log(f"{name}: joined the tournament (virtual)")
            if assigned_book(name):
                register(state, [name], today, log)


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
        if left is None or not WINDOW[0] <= left <= WINDOW[1]:
            print(f"Not {WINDOW[0]}-{WINDOW[1]} minutes before the US close ({'closed today' if left is None else f'{left:.0f} min'}). Nothing to do.")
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
                                "seen": price, "why": why, "live": trades_real(name, s)})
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
                            "live": trades_real(name, s)})
            free -= 1
    for a in actions:
        print(f"{a['strategy']}: {a['side']} {a['symbol']} near {a['seen']:.2f}"
              f"{' (real orders)' if a['live'] else ''} - {a['why']}")
    if not actions:
        print("No signals or exits today.")
    if dry:
        place_live([a for a in actions if a["live"] or a["side"] == "SELL"], today, state, dry=True)
        return 0
    state["pending"] = [a for a in state.get("pending", []) if a["date"] != today] + actions
    state["last_day"] = today
    save_state(state)
    # real orders: buys of strategies that trade real money; every exit (place_live checks
    # whether the strategy really holds the stock), and sells of real shares it no longer tracks
    real = [a for a in actions if a["live"] or a["side"] == "SELL"]
    place_live(real, today, state)
    if any(a["live"] for a in actions) or any(s["status"] == "live" for s in state["strategies"].values()):
        log_lab_equity(today)
    return 0


def assigned_book(name):
    """The bot whose swing money this strategy trades (bots.py "swing_entries"), else None."""
    import bots
    return next((b for b, cfg in bots.BOTS.items() if cfg.get("swing_entries") == name), None)


def trades_real(name, s):
    """Does this strategy buy with real paper orders: "assigned" (a bot's book) or "live" (Lab)?"""
    return s["status"] in ("assigned", "live")


def real_prefix(name):
    """(book, orderRef prefix) of a strategy's real orders."""
    import bots
    book = assigned_book(name)
    if book:
        return book, bots.BOTS[book]["extra_refs"]["dip"]
    return "lab", f"{REF}{name[:12]}-"


def connect():
    from ib_async import IB
    ib = IB()
    ib.connect("127.0.0.1", PAPER_PORT, clientId=CLIENT_ID, timeout=20)
    accounts = ib.managedAccounts()
    if not accounts or not all(a.startswith("DU") for a in accounts):
        ib.disconnect()
        sys.exit(f"Accounts {accounts} are not paper accounts (must start with DU). Refusing to run.")
    return ib, accounts[0]


def place_live(actions, today, state, dry=False):
    """Market-on-close paper orders. A strategy assigned to a bot (bots.py "swing_entries")
    trades from that bot's book; live tournament strategies trade from the Lab book. Sizes shrink
    by half while SPY is below its 200-day average (market_switch.py)."""
    import bots
    from market_switch import spy_switch
    from ib_async import Order, Stock
    switch = spy_switch()
    factor = switch["factor"]
    ib, account = connect()
    try:
        ledger = bots.sync_ledger(ib, dry_run=True, log=lambda m: None)
        prices = bots.account_prices(ib, account)
        books = {n: bots.Book(n, ledger) for n in bots.BOTS}
        taken = {p.contract.symbol for p in ib.positions(account) if p.position} | \
                {t.contract.symbol for t in ib.openTrades() if not t.isDone()}

        def held_by(name):
            """{IBKR symbol: shares} this strategy's own real orders hold."""
            book, prefix = real_prefix(name)
            out = {}
            for r in ledger:
                if r["bot"] == book and r["order_ref"].startswith(prefix):
                    out[r["symbol"]] = out.get(r["symbol"], 0.0) + float(r["shares"]) * (1 if r["side"] == "BUY" else -1)
            return {k: min(v, books[book].positions().get(k, 0)) for k, v in out.items() if v > 1e-9}

        # real shares a strategy no longer tracks (no virtual position, no buy pending) are sold
        orders = list(actions)
        sells = {(a["strategy"], a["symbol"]) for a in actions if a["side"] == "SELL"}
        for name, s in state["strategies"].items():
            tracked = set(s["positions"]) | {a["symbol"] for a in state.get("pending", [])
                                             if a["strategy"] == name and a["side"] == "BUY"}
            for sym_ib in held_by(name):
                sym = sym_ib.replace(" ", "-")
                if sym not in tracked and (name, sym) not in sells:
                    orders.append({"strategy": name, "side": "SELL", "symbol": sym, "seen": 0,
                                   "why": "real shares the strategy no longer tracks"})

        used = {}       # real money per strategy, at cost
        added_lab = 0.0
        for a in orders:
            book, prefix = real_prefix(a["strategy"])
            sym_ib = a["symbol"].replace("-", " ")
            holding = held_by(a["strategy"])
            if a["side"] == "SELL":
                qty = holding.get(sym_ib, 0)
                if qty <= 0:
                    continue            # a virtual-only position
                ref = f"{prefix}x-{sym_ib}"
            else:
                if sym_ib in taken:
                    print(f"{a['symbol']}: held or ordered already (this or another bot) - real buy skipped")
                    continue
                b = books[book]
                if a["strategy"] not in used:
                    used[a["strategy"]] = sum(q * b.avg.get(k, 0) for k, q in holding.items())
                if book == "lab":
                    per = min(LIMITS["max_position"], LIMITS["live_alloc"] / max(1, a.get("slots", 10))) * factor
                    cap = LIMITS["live_alloc"] * factor
                    if b.invested(prices) + added_lab + per > LIMITS["max_live"] * LIMITS["live_alloc"]:
                        print(f"{a['symbol']}: the Lab book is full - real buy skipped")
                        continue
                else:
                    cfg = bots.BOTS[book]
                    eq = b.equity(prices)
                    per = min(eq * cfg.get("dip_position_pct", 0.10) * factor,
                              eq * cfg.get("swing_overrides", {}).get("max_position_pct", 0.25))
                    cap = eq * cfg.get("dip_position_pct", 0.10) * a.get("slots", 10) * factor
                qty = math.floor(per / a["seen"])
                if qty < 1 or used[a["strategy"]] + qty * a["seen"] > cap + 1:
                    print(f"{a['symbol']}: no room for {a['strategy']} in the {book} book - real buy skipped")
                    continue
                used[a["strategy"]] += qty * a["seen"]
                added_lab += qty * a["seen"] if book == "lab" else 0.0
                ref = f"{prefix}{today}-{sym_ib}"
            if dry:
                print(f"{a['symbol']}: would place REAL {a['side']} {qty:g} market-on-close, {book} book "
                      f"({ref}, ${qty * (a['seen'] or 0):,.0f}) - {a['why']}")
                taken.add(sym_ib)
                continue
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
            taken.add(sym_ib)
            print(f"{a['symbol']}: REAL {a['side']} {qty:g} market-on-close, {book} book ({ref}) - "
                  f"{t.orderStatus.status} - {a['why']}")
            if t.orderStatus.status not in ("PreSubmitted", "Submitted", "Filled"):
                msgs = "; ".join(e.message for e in t.log if e.message)
                print(f"{a['symbol']}: market-on-close order failed (status {t.orderStatus.status or 'none'}) {msgs}")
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


_SPY = None


def spy_close():
    global _SPY
    if _SPY is None:
        _SPY = load_px()["Close"]["SPY"].dropna()
    return _SPY


def excess_pct(x):
    """The trade's % return minus SPY's from the entry close to the exit close."""
    spy = spy_close()
    a = spy.asof(pd.Timestamp(x["date_in"]))
    b = spy.asof(pd.Timestamp(x["date_out"]))
    if a != a or b != b:                 # no SPY price (NaN): judge it on its own return
        return float(x["pnl_pct"])
    return float(x["pnl_pct"]) - (b / a - 1) * 100


def mean_t(v):
    """(average, t-statistic = average / standard error); t is 0 with fewer than 2 values."""
    n = len(v)
    if not n:
        return 0.0, 0.0
    m = sum(v) / n
    if n < 2:
        return m, 0.0
    sd = (sum((x - m) ** 2 for x in v) / (n - 1)) ** 0.5
    return m, (m / (sd / n ** 0.5) if sd > 0 else 0.0)


def stats(name, s, trades):
    t = [x for x in trades if x["strategy"] == name]
    pct = [float(x["pnl_pct"]) for x in t]
    exc = [excess_pct(x) for x in t]
    ex_avg, ex_t = mean_t(exc)
    last_avg, last_t = mean_t(exc[-LIMITS["demote_window"]:])
    return {"trades": len(t), "win_pct": round(100 * sum(p > 0 for p in pct) / len(pct)) if pct else 0,
            "avg_pct": sum(pct) / len(pct) if pct else 0.0,
            "excess_pct": ex_avg, "t": ex_t, "last_excess_pct": last_avg, "last_t": last_t,
            "pnl": sum(float(x["pnl"]) for x in t), "days": (dt.date.today() - dt.date.fromisoformat(s["joined"])).days,
            "open": len(s["positions"]), "equity": s.get("equity", BOOK), "max_dd_pct": s.get("max_dd_pct", 0.0)}


def losing(st):
    """Live or assigned: the last demote_window trades clearly trail SPY."""
    return (st["trades"] >= LIMITS["demote_window"] and st["last_excess_pct"] < 0
            and st["last_t"] <= LIMITS["demote_max_t"])


def losing_why(st):
    return (f"last {LIMITS['demote_window']} trades trailed SPY by {st['last_excess_pct']:+.2f}% each "
            f"(t {st['last_t']:.1f})")


def dead(st):
    """Virtual or paused: enough trades, clearly trailing SPY."""
    return (st["trades"] >= LIMITS["off_min_trades"] and st["excess_pct"] < 0
            and st["t"] <= LIMITS["demote_max_t"])


def dead_why(st):
    return f"{st['trades']} trades trailing SPY by {st['excess_pct']:+.2f}% each (t {st['t']:.1f})"


def cmd_decide():
    state, trades = load_state(), read_trades()
    today = dt.date.today().isoformat()
    moves = []
    live = [n for n, s in state["strategies"].items() if s["status"] == "live"]
    ready = []
    for name, s in state["strategies"].items():
        st = stats(name, s, trades)
        ev = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in st.items()}
        if s["status"] == "assigned":            # a bot's swing money (bots.py): pause on bad results
            if losing(st):
                moves.append({"strategy": name, "from": "assigned", "to": "paused", "evidence": ev,
                              "why": losing_why(st)})
            elif st["max_dd_pct"] > LIMITS["max_drawdown_pct"]:
                moves.append({"strategy": name, "from": "assigned", "to": "paused", "evidence": ev,
                              "why": f"drawdown {st['max_dd_pct']:.1f}% > {LIMITS['max_drawdown_pct']}%"})
            continue
        if s["status"] == "paused":              # resumes like a promotion (needs the critic)
            if dead(st):
                moves.append({"strategy": name, "from": "paused", "to": "off", "evidence": ev,
                              "why": dead_why(st)})
            elif (st["last_excess_pct"] >= LIMITS["promote_min_avg_pct"] and st["last_t"] >= LIMITS["promote_min_t"]
                  and st["max_dd_pct"] <= LIMITS["max_drawdown_pct"]):
                moves.append({"strategy": name, "from": "paused", "to": "assigned", "evidence": ev,
                              "why": f"last trades beat SPY by {st['last_excess_pct']:+.2f}% each (t {st['last_t']:.1f}) again"})
            continue
        if s["status"] == "live":
            if losing(st):
                moves.append({"strategy": name, "from": "live", "to": "virtual", "evidence": ev,
                              "why": losing_why(st)})
            elif st["max_dd_pct"] > LIMITS["max_drawdown_pct"]:
                moves.append({"strategy": name, "from": "live", "to": "virtual", "evidence": ev,
                              "why": f"drawdown {st['max_dd_pct']:.1f}% > {LIMITS['max_drawdown_pct']}%"})
        elif s["status"] == "virtual":
            if dead(st):
                moves.append({"strategy": name, "from": "virtual", "to": "off", "evidence": ev,
                              "why": dead_why(st)})
            elif (st["trades"] >= LIMITS["promote_min_trades"] and st["days"] >= LIMITS["promote_min_days"]
                  and st["excess_pct"] >= LIMITS["promote_min_avg_pct"] and st["t"] >= LIMITS["promote_min_t"]
                  and st["pnl"] > 0 and st["max_dd_pct"] <= LIMITS["max_drawdown_pct"]):
                ready.append((st["t"], name, ev))
    room = LIMITS["max_live"] - len(live) + sum(m["to"] != "live" and m["from"] == "live" for m in moves)
    for _, name, ev in sorted(ready, reverse=True)[:max(0, room)]:
        moves.append({"strategy": name, "from": "virtual", "to": "live", "evidence": ev,
                      "why": f"{ev['trades']} trades beating SPY by {ev['excess_pct']:+.2f}% each after costs "
                             f"(t {ev['t']:.1f}), drawdown {ev['max_dd_pct']:.1f}%"})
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
        if m["to"] in ("live", "assigned") and m["strategy"] not in approved:
            done.append(f"{m['strategy']}: promotion to live NOT applied "
                        f"({'critic did not run' if critic is None else 'critic did not approve'})")
            continue
        s["status"], s["since"] = m["to"], p["date"]
        if m["to"] == "paused":
            s["was_paused"] = True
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
    lines = ["| strategy | status | since | trades | win | avg/trade | vs SPY/trade | t | P&L | book | max dd | open |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, s in sorted(state["strategies"].items(), key=lambda kv: kv[1]["status"]):
        st = stats(name, s, trades)
        lines.append(f"| {name} | {s['status']} | {s['since']} | {st['trades']} | {st['win_pct']}% | "
                     f"{st['avg_pct']:+.2f}% | {st['excess_pct']:+.2f}% | {st['t']:.1f} | {st['pnl']:+,.0f} | {st['equity']:,.0f} | "
                     f"{st['max_dd_pct']:.1f}% | {st['open']} |")
    text = ("# Strategy tournament\n\nVirtual books of $100,000 each, filled at the official close "
            "+0.1% costs per side. \"vs SPY\" is each trade's return minus SPY's over the same days; t is that "
            "average divided by its standard error (promotion needs t >= 2).\n\n" + "\n".join(lines) + "\n")
    PUBLIC.mkdir(parents=True, exist_ok=True)
    (PUBLIC / "scoreboard.md").write_text(text, encoding="utf-8")
    return text


def cmd_short():
    """One line per strategy, for Telegram."""
    state, trades = load_state(), read_trades()
    out = []
    for name, s in state["strategies"].items():
        st = stats(name, s, trades)
        out.append(f"{name} ({s['status']}): {st['trades']} trades, avg {st['avg_pct']:+.2f}% "
                   f"({st['excess_pct']:+.2f}% vs SPY, t {st['t']:.1f}), "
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
