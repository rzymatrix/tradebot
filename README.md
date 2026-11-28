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

## Files

| File | Purpose |
|---|---|
| `trader_ibkr.py` | Swing trade executor (IBKR paper) |
| `intraday_momentum.py` | Intraday momentum trader (IBKR paper) |
| `yf_shim.py` | Runs tradermonty skill scripts with Yahoo Finance prices instead of FMP |
| `earnings_check.py` | Next earnings date per ticker (Yahoo) |
| `ibkr_test.py` | Read-only connection test |
| `run_daily.ps1`, `run_intraday.ps1` | Scheduled runners |
| `setup_schedule.ps1` | Creates the Windows scheduled tasks |
| `trader.py` | Older Alpaca paper version |

## Setup

```
pip install ib_async yfinance pandas
setx FMP_API_KEY <your key>
python ibkr_test.py
powershell -ExecutionPolicy Bypass -File setup_schedule.ps1
```

IB Gateway must be running and logged in to the **paper** account (API port 4002).
The scripts refuse to run on any account that does not start with `DU`.

Not investment advice. Paper trading only.
