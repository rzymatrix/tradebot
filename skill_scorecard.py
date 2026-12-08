"""skill_scorecard.py - read-only: do the learned skills actually help?

The market analysis (paper-watchlist-builder) logs every time a learned skill or lesson changed a
choice, in lessons/skill_effects.csv:
    date,skill,symbol,action,price,why        action = dropped | ranked_down | ranked_up | kept
This script checks each effect after HOLD trading days with Yahoo daily prices: the stock's return
from the close of that day vs SPY over the same days. A skill helps when the stocks it dropped or
ranked down did WORSE than SPY, and the ones it ranked up did BETTER.

    python skill_scorecard.py          per skill: effects checked, average excess return, verdict
The nightly review runs it and deletes or fixes skills that hurt (daily-review skill).
"""
import csv
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
EFFECTS = HERE / "lessons" / "skill_effects.csv"
HOLD = 10            # trading days after the effect
MIN_EFFECTS = 20     # before a verdict
THRESHOLD = 0.5      # percentage points of average excess return that count as a real effect


def load_effects():
    if not EFFECTS.exists():
        return []
    with EFFECTS.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    seen, out = set(), []
    for r in rows:      # the analysis runs 3 times a day: count each (day, skill, stock, action) once
        key = (r.get("date"), r.get("skill"), (r.get("symbol") or "").upper(), r.get("action"))
        if all(key) and key not in seen:
            seen.add(key)
            out.append(dict(r, symbol=key[2]))
    return out


def main():
    effects = load_effects()
    if not effects:
        print("No skill effects logged yet (lessons/skill_effects.csv).")
        return 0
    import yfinance as yf
    syms = sorted({e["symbol"].replace(".", "-") for e in effects} | {"SPY"})
    start = min(e["date"] for e in effects)
    px = yf.download(syms, start=start, interval="1d", auto_adjust=True, progress=False)["Close"]
    if isinstance(px, pd.Series):
        px = px.to_frame()
    px.index = px.index.tz_localize(None)
    by_skill = {}
    for e in effects:
        sym = e["symbol"].replace(".", "-")
        if sym not in px.columns:
            continue
        after = px[px.index >= e["date"]]
        if len(after) <= HOLD:
            continue                        # not old enough yet
        r = after[sym].iloc[HOLD] / after[sym].iloc[0] - 1
        m = after["SPY"].iloc[HOLD] / after["SPY"].iloc[0] - 1
        if r != r or m != m:
            continue
        sign = -1 if e["action"] in ("dropped", "ranked_down") else 1
        # "score" > 0 means the skill was right: dropped stocks lagged, ranked-up stocks led
        by_skill.setdefault(e["skill"], []).append({"excess": (r - m) * 100, "score": sign * (r - m) * 100,
                                                    "action": e["action"]})
    pending = len(effects) - sum(len(v) for v in by_skill.values())
    print(f"Learned skills scorecard ({HOLD} trading days after each effect, vs SPY); "
          f"{pending} effect(s) too recent to judge.")
    for skill, rows in sorted(by_skill.items()):
        n = len(rows)
        score = sum(r["score"] for r in rows) / n
        acts = ", ".join(f"{a} {sum(r['action'] == a for r in rows)}" for a in
                         ("dropped", "ranked_down", "ranked_up", "kept") if any(r["action"] == a for r in rows))
        if n < MIN_EFFECTS:
            verdict = f"too early ({n}/{MIN_EFFECTS})"
        elif score >= THRESHOLD:
            verdict = "HELPS"
        elif score <= -THRESHOLD:
            verdict = "HURTS - delete or fix it"
        else:
            verdict = "no clear effect - simplify or delete"
        print(f"  {skill}: {n} effects ({acts}), right by {score:+.2f} points on average -> {verdict}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
