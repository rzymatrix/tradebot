# tradebot

Paper-trading bot for Interactive Brokers (IB Gateway, paper account only).

## Two bots, one paper account

Two bots trade side by side for comparison, each with its own $100,000 book (`bots.py`;
the paper account is set to $200,000). A third book, **Lab**, trades only the strategies that
earned it in the strategy tournament (section 7):

| | Main (careful, the comparison bot) | Risky |
|---|---|---|
| Swing strategy | breakouts from `watchlist.json` (Claude's analysis), bracket orders | **dip in a leader** (`strategies/dip_in_leader.py`, via `tournament.py`): 10% of the book per stock, market-on-close, stop on a daily close 3x ATR below, sold after 20 days |
| Swing on/off (both) | SPY vs its 200-day average (`market_switch.py`): above = full size; below = half size, at most 50% of the book | same |
| Idle cash (both) | parked (`parking.py`): RSP equal-weight index fund while SPY is above its 200dma, SGOV Treasury bills while below; 10% kept as cash | same, 20% kept as cash |
| Risk per swing trade / max position | 1% / 15% | dip: 10% per stock, max 10 stocks |
| Reward/risk, stop distance | >= 2, within 10% | - |
| Intraday: posture from the analysis | no new buys on cash/defensive days | keeps buying, at least 30% of its book |
| Intraday trade size, volume trigger | 5%, 1.5x (half size on probation) | 10%, 1.2x (half size on probation) |
| Order tags | `pst-`, `pim-`, `ppk-` (index fund) | `rst-`, `rim-`, `rdl-` (dip), `rpk-` (index fund) |

Changes of 09 Dec (the user's decision, from the study sessions' 10-22 years of data): breakouts and
VCPs did no better than the average stock, while dips in leaders did +1.6% per trade; fixed profit
targets and resting stops did worse than a stop on the daily close; every "go to cash" signal cost
return except SPY below its 200dma; idle cash at 0% threw away most of the gain. Main keeps the old
approach as the comparison. Intraday trades run at **half size until the rules show a profit at the
prices the bot saw over 20 trading days** (`bots.INTRADAY_PROBATION`, `intraday_real.csv`).

IBKR sees one account, so each bot's money is rebuilt from IBKR's own fills: every run copies new
executions into `fills_ledger.csv`, and each fill belongs to the bot whose tag is on the order.
The bots never hold the same stock at once (IBKR would merge the positions). Account interest is
not counted in either book. The daily Telegram report shows every book, each against simply
holding SPY and RSP since its first day. The index fund (RSP) is held by several books at once; the
books keep their own shares, and it never counts as "invested" for the exposure limits.

## How it works

1. **Market analysis (`run_daily.ps1`, weekdays 16:35 Kyiv / 9:35 New York, then hourly until 22:35)**
   Claude Code runs the `paper-watchlist-builder` skill (`.claude/skills/`), which uses the
   [tradermonty/claude-trading-skills](https://github.com/tradermonty/claude-trading-skills) skills
   (distribution days, follow-through day, breadth, uptrend, market top, macro regime, sectors,
   exposure coach, VCP screener, breakout planner) and writes `watchlist.json`:
   market posture, exposure ceiling and up to 5 breakout candidates.
2. **Every 5 minutes (`run_intraday.ps1`, during US market hours)**
   - `trader_ibkr.py` - main's swing trades from the watchlist: bracket orders (entry, stop,
     target), stops raised to breakeven at +1R, stale entries cancelled; sized by the market switch.
     For risky it only manages old breakout positions (its swing money trades dip in a leader).
   - `intraday_momentum.py` - intraday momentum on 5-minute bars (VWAP + 20-bar EMA + volume),
     protective stops, flat before the close. Follows the latest market posture (updated hourly) for new buys.
   - **18-35 minutes before the close (`run_tournament.ps1`; starts every 10 minutes 19:20-22:50 Kyiv, acts once by the
     exchange calendar, so half days and clock-change weeks work; a rejected market-on-close order goes to Telegram)**: `tournament.py day` (the strategies,
     including risky's dip-in-a-leader orders) and `parking.py` (idle cash into RSP or SGOV Treasury bills).
0. **Pre-market check (`run_precheck.ps1`, 10 minutes before the US open)** - `health_check.py` checks
   IB Gateway (logged in to a paper account), the scheduled tasks, the claude CLI, the FMP key and
   Yahoo prices, then sends "everything is working" or a list of what is wrong to Telegram.
   - Automatic fixes before/while each run (Telegram says when it fixed something by itself):
     a script gets at most 50 seconds; a bot script left over from an earlier run (which would
     block its IBKR client id) is stopped; extra IB Gateway windows that aren't serving the API
     are closed; and if no Gateway is running it is started through IBC (`start_gateway.ps1`).
   - `alerts.py` - problem alerts to Telegram during market hours: IB Gateway unreachable, a stuck
     or crashed script, IBKR errors, books that don't match IBKR, or the market analysis not updating
     the watchlists. One message when a problem starts, a reminder every hour, and "fixed" when it ends.
3. **End-of-day report (`run_report.ps1`, weekdays 23:10 Kyiv)** - `daily_report.py --telegram` sends
   today's buys/sells with P&L, open positions, each book against holding SPY/RSP since its start,
   and the intraday result at the prices the bot saw (also recorded in `intraday_real.csv`).
   Then upkeep: missing/disabled scheduled tasks are re-created/re-enabled, and logs and reports
   older than 30 days are deleted. (The hourly analysis also retries once if it fails.)
4. **Nightly learning review (`run_review.ps1`, weekdays 23:25 Kyiv)** - Claude's `daily-review`
   skill studies every trade of the day with `trade_postmortem.py` (how far each trade went for and
   against us, and what the stock did after the exit), finds the costliest mistakes and what worked,
   and learns from them:
   - adds each trade to `lessons/trade_journal.csv`, so patterns build up over the days,
   - rewrites `lessons/LESSONS.md` and writes `lessons/review-<date>.md`,
   - checks with `skill_scorecard.py` whether each learned skill's choices beat SPY 10 days later,
     and deletes skills that hurt,
   - creates or improves analysis skills in `lessons/skills/learned-*/` (logged in
     `lessons/changes.md`), which the hourly market analysis follows when it picks stocks,
   - sends a "what I learned today" message to Telegram.

   Before Claude starts, two read-only scripts study the whole market (results in `lessons/market/`):
   - `market_study.py` - all ~500 S&P 500 stocks (Yahoo daily prices, 2 years): the day's biggest
     movers and what they looked like before the move, market conditions every day (trend, breadth,
     new highs/lows, VIX, leading sector), and a scorecard of common setups (5/10-day return vs SPY
     overall, lately, and in markets like today's).
   - `insider_buys.py` - open-market purchases by company insiders from SEC Form 4 filings
     (EDGAR, free), and which stocks have clusters of insider buying.

   The review learns from both, and the hourly analysis uses them when it ranks candidates.
   Learned skills only change how candidates are picked and ranked, inside the fixed limits.
   Changes to the bots' code or numbers (exits, sizing, risk) are proposals for you, never applied
   automatically.

5. **Nightly self-improvement (`run_improve.ps1`, 00:05 Kyiv after each trading day)** - Claude's
   `nightly-improve` skill tries one improvement to the intraday rules in `strategy_intraday.py`
   (shared by the live bot and `backtest.py`) and backtests it on the cached 5-minute prices
   (`backtest_data/`, growing every night). `improve_gate.py` keeps the change (git commit, tag
   `auto-<date>`, not pushed) only if main+risky P&L beats the live rules on both halves of the
   tuning days, with enough trades and no deeper drawdown, **and** is not worse on the newest 15
   trading days, which the tuning never sees (`backtest.py` hides them). A kept change must then hold
   up on 10 new live trading days to be **confirmed** (else it is undone); until then no new change
   is kept and the nightly run doesn't start Claude. The gate's record is in `improve_data/`. Result to Telegram. Size, exposure, paper checks and hours can't be changed
   by it. `python improve_gate.py history` / `undo` / `restore-baseline` (the 07 Dec rules,
   tag `baseline-2026-12-07`; plain copies in `versions/`).
   Note: the IBKR paper account fills with 15-minute-delayed prices, so intraday paper P&L is
   distorted; the backtest is the honest measure. The daily report and the review also show the
   intraday P&L at the prices the bot actually acted on (`signal_pnl.py`).

6. **Study sessions (`run_study.ps1`)** - 1 hour at 01:45 Kyiv after each trading day
   (`PaperTraderStudy`) and 3 hours on Saturday and Sunday at 06:00 Kyiv (`PaperTraderStudyWeekend`).
   Claude's `study-hour` skill works through `lessons/research_queue.md`: it writes research scripts in
   `research/`, runs them only through `study_tools.py` (which refuses imports, file writes, processes
   or IBKR access, and restores any protected file a script changes), reads research on the web, and
   turns findings that hold in both halves of the history into lessons and learned skills. Notes go
   to `lessons/research/`; a summary goes to Telegram. If Claude finishes early it is restarted with
   the time left, so the whole session is used.

7. **Strategy lab and tournament.** Several strategies compete on real prices; fixed rules decide
   which ones trade.
   - **Lab (`run_study.ps1 -Skill strategy-lab`, 03:00 Kyiv every day, 1 hour):** Claude's
     `strategy-lab` skill studies the market for new strategy ideas, writes the rules down before
     testing, develops each on one half of the S&P 500 (`research_lib.stock_split()`, "A") and tests
     it once on the other half ("B", stocks it never saw) and in both halves of the history. A
     strategy that passes becomes a file `strategies/lab_<name>.py` and joins the tournament.
     Scoreboard of ideas: `lessons/strategies/scoreboard.md`.
   - **Tournament (`tournament.py`):** every strategy in `strategies/` (first one:
     `dip_in_leader.py`, from the study sessions) has a virtual $100,000 book, filled at the official
     close plus 0.1% costs per side. 18-35 minutes before the US close
     (`run_tournament.ps1`, task `PaperTraderTournament`) it records each strategy's buys and sells;
     at night it fills them at the close and applies fixed rules (`LIMITS` in `tournament.py`):
     each trade counts as its return **minus SPY's over the same days**, and the average must be clear
     of noise (t-statistic = average / standard error). A virtual strategy goes **live** after at least
     20 trades and 30 days beating SPY by +0.3% or more per trade with t >= 2 and a drawdown under 15%;
     a live one goes back to virtual if its last 40 trades trail SPY with t <= -1 (or the drawdown
     passes 15%); a virtual one is switched **off** after 40 trades trailing SPY with t <= -1.
     At most 3 live at once.
   - **Live** strategies place real paper orders (market-on-close) from a third book, **Lab**
     ($100,000, orders tagged `lab-`, in the daily report): at most $30,000 per strategy and $6,000
     per stock, never a stock another bot holds.
   - **Assigned:** a strategy can trade a bot's own swing money instead (`bots.py`
     `"swing_entries"`, your decision): dip_in_leader trades the risky book (orders `rdl-`). If its
     last 40 trades trail SPY with t <= -1 or its drawdown passes 15% it is **paused** (no new buys); it
     resumes only with the critic's approval.
     `dip_in_leader_rs90.py` is the same rule limited to the RS top 10% (the 09 Dec study's
     suggestion), running virtually beside it so you can compare before choosing it in `bots.py`.
   - **Critic:** the lab session first checks every proposed promotion (too few trades, one lucky
     trade, results far from the backtest, bugs) and must approve it; demotions need no approval.
   - The record is in `tournament_data/` (Claude can read it but not change it); the scoreboard and
     moves are in the lab's Telegram message. The limits are yours: the lab and critic can't change
     them.

**IB Gateway login (IBC).** IBC 3.24.2 is in `ibc\` (not committed). It logs Gateway in to the paper
account by itself, including the nightly restart and the weekly full login. To turn it on, put
your paper username and password in `ibc\config.ini` (`IbLoginId=`, `IbPassword=`) yourself.
Then Gateway starts when you sign in to Windows (task `PaperTraderGateway`) and whenever the 5-minute
runner finds none running. After that, don't start Gateway by hand.

## Files

| File | Purpose |
|---|---|
| `bots.py` | The two bots' settings and books (fills ledger) |
| `trader_ibkr.py` | Swing trade executor (IBKR paper), `--bot main` or `--bot risky` |
| `intraday_momentum.py` | Intraday momentum trader (IBKR paper), `--bot main` or `--bot risky` |
| `yf_shim.py` | Runs tradermonty skill scripts with Yahoo Finance prices instead of FMP |
| `earnings_check.py` | Next earnings date per ticker (Yahoo) |
| `ibkr_test.py` | Read-only connection test |
| `daily_report.py` | Read-only end-of-day report (fills, P&L, balance), sent to Telegram |
| `health_check.py` | Read-only pre-market health check, sent to Telegram |
| `alerts.py` | Telegram alerts for problems found while the bots run |
| `run_daily.ps1`, `run_intraday.ps1`, `run_report.ps1`, `run_precheck.ps1`, `run_review.ps1` | Scheduled runners |
| `start_gateway.ps1` | Starts IB Gateway through IBC (paper only) |
| `.claude/skills/daily-review` | Nightly learning review that writes `lessons/` and `learned-*` skills |
| `strategy_intraday.py` | The intraday buy/sell rules (the only file the nightly improvement changes) |
| `backtest.py`, `improve_gate.py` | Backtest of those rules, and the gate that keeps or undoes changes |
| `study_tools.py`, `research_lib.py` | The study sessions' sandbox: checks and runs research scripts; read-only data helpers |
| `market_study.py`, `insider_buys.py` | Read-only nightly market study (S&P 500 movers, conditions, setup scorecard) and SEC insider purchases |
| `skill_scorecard.py` | Read-only: did each learned skill's choices (logged in `lessons/skill_effects.csv`) beat SPY 10 days later? The review deletes skills that hurt |
| `history_ibkr.py` | One-off backfill of older 5-minute bars from IBKR into `backtest_data/` (months instead of Yahoo's 60 days) |
| `trade_postmortem.py` | Read-only: what each trade did while open and after the exit (Yahoo prices) |
| `signal_pnl.py` | Read-only: intraday P&L at the prices the bot saw (paper fills use 15-minute-old prices); a line in the daily report |
| `market_switch.py`, `parking.py` | SPY vs its 200-day average (swing on/off and size); idle cash parked in RSP (strong market) or SGOV Treasury bills (weak) |
| `tournament.py`, `strategies/` | Strategy tournament (virtual books, fixed promotion rules, Lab book orders); strategy files |
| `run_tournament.ps1`, `run_study.ps1` | Tournament step near the close; study and lab sessions |
| `.claude/skills/strategy-lab` | Daily lab session: tournament critic, then new strategies tested on unseen stocks |
| `setup_schedule.ps1` | Creates the Windows scheduled tasks |
| `trader.py` | Older Alpaca paper version |

## Setup

```
pip install ib_async yfinance pandas pyyaml pandas_market_calendars
setx FMP_API_KEY <your key>
setx TELEGRAM_BOT_TOKEN <token from @BotFather>
python daily_report.py --telegram-setup      # after messaging your bot; prints the chat id
setx TELEGRAM_CHAT_ID <chat id>
python ibkr_test.py
powershell -ExecutionPolicy Bypass -File setup_schedule.ps1
```

IB Gateway must be running and logged in to the **paper** account (API port 4002).
The scripts refuse to run on any account that does not start with `DU`.

Not investment advice. Paper trading only.
