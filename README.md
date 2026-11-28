# tradebot

Paper-trading bot for Interactive Brokers (IB Gateway, paper account only).

## How it works

1. **Market analysis (`run_daily.ps1`, weekdays 16:35 Kyiv / 9:35 New York, then hourly until 22:35)**
   Claude Code runs the `paper-watchlist-builder` skill (`.claude/skills/`), which uses the
   [tradermonty/claude-trading-skills](https://github.com/tradermonty/claude-trading-skills) skills
   (distribution days, follow-through day, breadth, uptrend, market top, macro regime, sectors,
   exposure coach, VCP screener, breakout planner) and writes `watchlist.json`:
   market posture, exposure ceiling and up to 5 breakout candidates.
2. **Every 5 minutes (`run_intraday.ps1`, during US market hours)**
   - `trader_ibkr.py` - swing trades from the watchlist: bracket orders (entry, stop, target),
     stops raised to breakeven at +1R, stale entries cancelled.
   - `intraday_momentum.py` - intraday momentum on 5-minute bars (VWAP + 20-bar EMA + volume),
     protective stops, flat before the close. Follows the latest market posture (updated hourly) for new buys.
3. **End-of-day report (`run_report.ps1`, weekdays 23:10 Kyiv)** - `daily_report.py --telegram` sends
   today's buys/sells with P&L, open positions and the account's daily gain/loss to Telegram.

## Files

| File | Purpose |
|---|---|
| `trader_ibkr.py` | Swing trade executor (IBKR paper) |
| `intraday_momentum.py` | Intraday momentum trader (IBKR paper) |
| `yf_shim.py` | Runs tradermonty skill scripts with Yahoo Finance prices instead of FMP |
| `earnings_check.py` | Next earnings date per ticker (Yahoo) |
| `ibkr_test.py` | Read-only connection test |
| `daily_report.py` | Read-only end-of-day report (fills, P&L, balance), sent to Telegram |
| `run_daily.ps1`, `run_intraday.ps1`, `run_report.ps1` | Scheduled runners |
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
