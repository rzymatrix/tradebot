# tradebot

Two IBKR **paper** trading bots (main and risky) share one paper account. See README.md.

- Paper only: port 4002, accounts starting with `DU`. Never handle IBKR passwords or tokens.
- Before working on the bots, read `lessons/LESSONS.md` (if it exists). The nightly
  `daily-review` skill writes it from each day's trades, problems and fixes. Its rule suggestions
  are for the user to approve; don't apply them without being asked.
- `lessons/skills/learned-*` are analysis skills the nightly review creates from the trade journal
  (`lessons/trade_journal.csv`). They are local and not committed.
- Logs are in `logs/`; each day's full review is in `lessons/review-<date>.md`.
