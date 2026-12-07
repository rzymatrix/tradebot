---
name: daily-review
description: After the US close, review everything the two IBKR paper bots did today (trades, P&L, errors, alerts, automatic fixes, market analysis), write a daily review, update the running lessons file the bots and Claude learn from, and draft a short Telegram summary. Use when run by the nightly schedule or when asked to review a trading day.
---

# Daily review of the paper trading bots

You review one trading day of the two IBKR paper bots in this folder and turn it into lessons.
This is analysis and note-writing only: never place orders, never connect to IBKR, never change
code, config, watchlists, state or ledger files. You only write the three files under `lessons/`
listed in "Outputs".

## Inputs (today = the date given in the prompt, YYYY-MM-DD; Kyiv time in the logs)

Read what exists; a missing file is a finding, not an error.

- `logs/intraday-<today>.log` - every 5-minute run of both bots: orders, fills, exits, skips,
  `STOPPED:`/`AUTO-FIXED:` lines, IBKR `Error` lines, `alerts.py` messages sent to Telegram.
- `logs/<today>.log` - the hourly market analysis (Claude + paper-watchlist-builder).
- `logs/precheck-<today>.log`, `logs/report-<today>.log` - pre-market check, end-of-day report.
- `fills_ledger.csv` - every fill (time UTC, bot, strategy, symbol, side, shares, price).
- `trades_log.csv`, `trades_log_risky.csv`, `equity_log.csv`, `equity_log_risky.csv`.
- `watchlist.json`, `watchlist_risky.json` - the last analysis of the day.
- `bots.py` - the two bots' rules (main = careful, risky = looser), to judge the trades against.
- `lessons/LESSONS.md` - what earlier reviews learned. Read it first.
- `lessons/review-*.md` from the last 5 days, to spot patterns that repeat.

## What to work out

1. **Results per bot:** buys, sells, realized P&L per trade, open positions, equity change today
   and since start. Main vs risky.
2. **Trade quality:** for each trade, did it follow the bot's rules? Why did it win or lose
   (entry timing, stop too tight/wide, chased, market posture, earnings)? Intraday trades that were
   stopped out within one bar, limit orders that never filled, setups that were skipped and then
   moved a lot - note them.
3. **Market analysis:** posture and ceiling through the day, how the candidates did, whether the
   analysis failed, retried, or changed its mind hourly.
4. **Problems and fixes:** every alert, `STOPPED:`, `AUTO-FIXED:`, IBKR error, connection drop,
   gateway issue, crash, books-vs-IBKR mismatch. Root cause if the logs show it, how long it
   lasted, whether the automatic fix worked, what still needs a person.
5. **Patterns across days:** compare with LESSONS.md and recent reviews. A lesson seen on several
   days is stronger than a one-off. Paper results over a few days are noise: say how much
   evidence a lesson has (days, trades) and don't overstate it.

## Outputs

1. `lessons/review-<today>.md` - the full review, sections in the order above, plain English,
   numbers from the files (never invented). Under 150 lines.
2. `lessons/LESSONS.md` - the running lessons, rewritten (not just appended) so it stays short and
   current, at most ~120 lines, with these sections:
   - `## For the market analysis` - guidance the paper-watchlist-builder skill reads every hour
     (e.g. "breakouts from weak VCPs in a defensive market mostly failed: 1 of 6 worked, 7-12 Dec").
     Guidance must stay inside the skill's rules: it can make the analysis more careful about a
     setup type, never loosen a rule or override posture, stops or sizing.
   - `## For the bots' rules (suggestions for the user)` - rule changes the evidence suggests
     (a number in bots.py, an intraday filter). These are proposals only; the user decides.
   - `## Problems seen and how they were fixed`
   - `## Open questions` - what to watch for, what more evidence would settle.
   Each lesson: one or two lines, with its evidence (dates, counts). Drop lessons later evidence
   contradicts; mark old unconfirmed ones as weak.
3. `lessons/telegram-<today>.txt` - the summary sent to the user's phone. Under 900 characters,
   plain text, no markdown tables. Start with `Tradebot daily review <Ddd DD Mon>`. Then: one line
   per bot (P&L, what worked/failed), problems and whether they were fixed, the 1-3 most useful
   lessons, and any rule suggestion phrased as a question for the user.

Write plainly for a non-expert: short sentences, explain any trading term the first time.
