"""
bots.py - the bots share one IBKR paper account, each with its own $100,000 book.

  main   careful rules (the original bot): orders tagged pst- (swing) and pim- (intraday)
  risky  looser rules for comparison:      orders tagged rst- (swing) and rim- (intraday)
  lab    the strategy tournament's live strategies (tournament.py): orders tagged lab-

IBKR only sees one account, so each bot's money is tracked here, from IBKR's own fills:
every run copies new executions into fills_ledger.csv, and each fill belongs to the bot whose
tag is on the order. A bot's book = its starting capital - what it bought + what it sold
- commissions, plus its shares at the current price. Interest on the account's cash is not
part of either book. The bots never hold the same stock at the same time (IBKR would merge
the two positions), so every share in the account belongs to exactly one bot.
"""
import csv
import datetime as dt
from pathlib import Path

HERE = Path(__file__).resolve().parent
LEDGER = HERE / "fills_ledger.csv"
LEDGER_HEADER = ["time", "exec_id", "bot", "strategy", "symbol", "side", "shares", "price",
                 "commission", "order_ref"]
UNSET = 1e300                      # IBKR's "no value"

BOTS = {
    "main": {
        "label": "Main",
        "capital": 100_000.0,
        "start": "2026-12-07",         # first day of this book (benchmark in the daily report)
        "swing_ref": "pst-", "intraday_ref": "pim-",
        "swing_client": 7, "intraday_client": 8,
        "watchlist": "watchlist.json",
        "swing_state": "state_ibkr.json", "intraday_state": "state_intraday.json",
        "trades_log": "trades_log.csv", "equity_log": "equity_log.csv",
        "config": "config.json",
        "swing_overrides": {},
        "intraday_overrides": {},
        "allow_cash_posture": False,   # cash/defensive posture -> no new INTRADAY buys (swing: market_switch.py)
        "min_exposure_pct": 0,
        "need_watchlist": True,        # no intraday buys until today's market check exists
        "swing_entries": "watchlist",  # breakout candidates from the hourly analysis (the comparison bot)
        "extra_refs": {"park": "ppk-"},   # index-fund parking (parking.py)
        "park_reserve": 0.10,          # cash kept free of the index fund (intraday trades)
    },
    "risky": {
        "label": "Risky",
        "capital": 100_000.0,
        "start": "2026-12-07",
        "swing_ref": "rst-", "intraday_ref": "rim-",
        "swing_client": 17, "intraday_client": 18,
        "watchlist": "watchlist_risky.json",
        "swing_state": "state_risky_swing.json", "intraday_state": "state_risky_intraday.json",
        "trades_log": "trades_log_risky.csv", "equity_log": "equity_log_risky.csv",
        "config": "config_risky.json",
        "swing_overrides": {
            "risk_per_trade": 0.02,       # 2% of the book lost if the stop is hit (main: 1%)
            "max_position_pct": 0.25,     # up to 25% of the book in one stock (main: 15%)
            "min_reward_risk": 1.5,       # main: 2.0
            "max_stop_distance": 0.12,    # main: 10%
            "max_chase": 0.03,            # main: 2%
        },
        "intraday_overrides": {
            "intraday_position_pct": 0.10,      # 10% of the book per trade (main: 5%)
            "intraday_volume_mult": 1.2,        # main: 1.5x average volume
            "intraday_no_entry_first_min": 5,   # main: 15
        },
        "allow_cash_posture": True,    # keeps buying on cash/defensive days...
        "min_exposure_pct": 30,        # ...with at least 30% of the book allowed in stocks
        "need_watchlist": False,
        # swing money trades "dip in a leader" (strategies/dip_in_leader.py) through tournament.py:
        # market-on-close buys, stop on a daily close 3x ATR below, sold after 20 trading days.
        # trader_ibkr.py places no new breakout entries for it (it still manages old ones).
        "swing_entries": "dip_in_leader",
        "dip_position_pct": 0.10,      # each dip position = 10% of the book (x0.5 below SPY's 200dma)
        "extra_refs": {"dip": "rdl-", "park": "rpk-"},
        "park_reserve": 0.20,
    },
    # Strategy tournament (tournament.py): real paper orders of the strategies that earned them,
    # market-on-close, tagged lab-<strategy>-. Not run by trader_ibkr.py / intraday_momentum.py.
    "lab": {
        "label": "Lab",
        "capital": 100_000.0,
        "start": "2026-12-09",
        "swing_ref": "lab-", "intraday_ref": "lbi-",
        "equity_log": "equity_log_lab.csv",
    },
}


# Idle cash is parked (parking.py): in RSP (equal-weight S&P 500) while SPY is above its 200-day
# average, in SGOV (0-3 month US Treasury bills, interest, barely moves) while it is below.
# Neither is counted as "invested" when the bots check their exposure limits.
PARK_SYMBOL = "RSP"            # strong market
SAFE_SYMBOL = "SGOV"           # weak market
PARK_SYMBOLS = (PARK_SYMBOL, SAFE_SYMBOL)

# Intraday trades run at a fraction of their size until the rules show a profit at the prices the
# bot saw (signal_pnl.py, recorded nightly in intraday_real.csv) over this many trading days.
INTRADAY_PROBATION = {"since": "2026-12-09", "days": 20, "factor": 0.5}


def bot_for_ref(ref):
    """(bot name, 'swing'/'intraday'/'dip'/'park') for an orderRef, or (None, None)."""
    ref = ref or ""
    for name, b in BOTS.items():
        if ref.startswith(b["swing_ref"]):
            return name, "swing"
        if ref.startswith(b["intraday_ref"]):
            return name, "intraday"
        for kind, prefix in b.get("extra_refs", {}).items():
            if ref.startswith(prefix):
                return name, kind
    return None, None


def all_refs():
    return tuple(r for b in BOTS.values()
                 for r in (b["swing_ref"], b["intraday_ref"], *b.get("extra_refs", {}).values()))


def intraday_size_factor(bot, log=None):
    """1.0, or INTRADAY_PROBATION["factor"] until the bot's intraday trades made money at the
    prices it saw over INTRADAY_PROBATION["days"] trading days since INTRADAY_PROBATION["since"]."""
    p = INTRADAY_PROBATION
    path = HERE / "intraday_real.csv"
    rows = []
    if path.exists():
        with path.open(newline="", encoding="utf-8") as f:
            rows = [r for r in csv.DictReader(f) if r["bot"] == bot and r["date"] >= p["since"]]
    pnl = sum(float(r["sig_pnl"]) for r in rows)
    if len(rows) >= p["days"] and pnl > 0:
        return 1.0
    if log:
        log(f"Intraday size x{p['factor']}: probation since {p['since']}, {len(rows)}/{p['days']} days "
            f"recorded, {pnl:+.2f} at the prices the bot saw")
    return p["factor"]


# ---------------------------------------------------------------- ledger
def read_ledger():
    if not LEDGER.exists():
        return []
    with LEDGER.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _write_ledger(rows):
    tmp = LEDGER.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LEDGER_HEADER)
        w.writeheader()
        w.writerows(rows)
    tmp.replace(LEDGER)


def sync_ledger(ib, dry_run=False, log=print):
    """Copy new bot fills from IBKR into the ledger. Returns the full ledger (list of dicts)."""
    rows = read_ledger()
    by_id = {r["exec_id"]: r for r in rows}
    changed = False
    for f in ib.reqExecutions():
        e, c = f.execution, f.contract
        if c.secType != "STK":
            continue
        bot, strategy = bot_for_ref(e.orderRef)
        if bot is None:
            continue
        cr = f.commissionReport
        comm = float(cr.commission) if cr and cr.commission and abs(cr.commission) < UNSET else 0.0
        row = by_id.get(e.execId)
        if row is None:
            row = {"time": e.time.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
                   "exec_id": e.execId, "bot": bot, "strategy": strategy, "symbol": c.symbol,
                   "side": "BUY" if e.side == "BOT" else "SELL", "shares": f"{e.shares:g}",
                   "price": f"{e.price:.4f}", "commission": f"{comm:.4f}", "order_ref": e.orderRef}
            rows.append(row)
            by_id[e.execId] = row
            changed = True
            log(f"ledger: {bot} {row['side']} {row['shares']} {c.symbol} @ {e.price:.2f} ({e.orderRef})")
        elif comm and float(row["commission"] or 0) == 0:
            row["commission"] = f"{comm:.4f}"       # commission report arrived after the fill
            changed = True
    if changed and not dry_run:
        rows.sort(key=lambda r: r["time"])
        _write_ledger(rows)
    return rows


# ---------------------------------------------------------------- books
class Book:
    """One bot's money and shares, rebuilt from the ledger."""

    def __init__(self, name, ledger, until=None):
        self.name = name
        self.capital = BOTS[name]["capital"]
        self.cash = self.capital
        self.realized = 0.0
        self.commissions = 0.0
        self.qty = {}          # symbol -> shares
        self.avg = {}          # symbol -> average cost per share
        self.fills = []
        for r in ledger:
            if r["bot"] != name or (until and r["time"] >= until):
                continue
            sym, sh, px = r["symbol"], float(r["shares"]), float(r["price"])
            comm = float(r["commission"] or 0)
            self.fills.append(r)
            self.commissions += comm
            self.cash -= comm
            q = self.qty.get(sym, 0.0)
            if r["side"] == "BUY":
                self.cash -= sh * px
                self.avg[sym] = (self.avg.get(sym, 0.0) * q + sh * px) / (q + sh)
                self.qty[sym] = q + sh
            else:
                self.cash += sh * px
                pnl = (px - self.avg.get(sym, px)) * sh
                self.realized += pnl
                self.fills[-1] = dict(r, pnl=pnl)
                self.qty[sym] = q - sh
            if abs(self.qty[sym]) < 1e-9:
                self.qty.pop(sym)
                self.avg.pop(sym, None)

    def positions(self):
        return {s: q for s, q in self.qty.items() if q}

    def invested(self, prices):
        """Market value of the stocks, without the parked cash (PARK_SYMBOLS)."""
        return sum(q * prices.get(s, self.avg.get(s, 0.0)) for s, q in self.positions().items()
                   if s not in PARK_SYMBOLS)

    def market_value(self, prices):
        return sum(q * prices.get(s, self.avg.get(s, 0.0)) for s, q in self.positions().items())

    def equity(self, prices):
        return self.cash + self.market_value(prices)

    def unrealized(self, prices):
        return sum((prices.get(s, self.avg[s]) - self.avg[s]) * q for s, q in self.positions().items())


def account_prices(ib, account):
    """{symbol: market price} for every stock position in the account."""
    return {i.contract.symbol: float(i.marketPrice) for i in ib.portfolio(account)
            if i.contract.secType == "STK" and i.marketPrice == i.marketPrice and i.marketPrice}


def reconcile(ib, account, ledger):
    """Problems where the bots' books disagree with the shares IBKR actually holds."""
    books = {n: Book(n, ledger) for n in BOTS}
    expected = {}
    for b in books.values():
        for s, q in b.positions().items():
            expected[s] = expected.get(s, 0.0) + q
    actual = {p.contract.symbol: float(p.position) for p in ib.positions(account)
              if p.contract.secType == "STK" and p.position}
    problems = []
    for s in sorted(set(expected) | set(actual)):
        if abs(expected.get(s, 0.0) - actual.get(s, 0.0)) > 1e-6:
            problems.append(f"{s}: IBKR holds {actual.get(s, 0):g} shares, the bots' books say "
                            f"{expected.get(s, 0):g}")
    return problems
