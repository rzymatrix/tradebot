"""
improve_gate.py - the safety gate for the nightly self-improvement. It is the only way a change to the
intraday bot's rules goes live. The nightly-improve skill edits strategy_intraday.py and then calls:

  python improve_gate.py prepare             update the price cache, check nothing is half-changed
  python improve_gate.py evaluate            backtest the edited rules against the live ones
  python improve_gate.py apply "<summary>"   keep the change if it passes (commit + tag), else undo it
  python improve_gate.py discard             undo the edit
  python improve_gate.py watch               check the last change on the days since it went live;
                                             undo it if it does worse than the version before it
  python improve_gate.py finish              end of the night: undo anything not applied, write the message
  python improve_gate.py status              exit 3 if the last kept change is still waiting for confirmation

For you:
  python improve_gate.py history             every change, kept, rejected or undone
  python improve_gate.py undo                undo the last kept change
  python improve_gate.py restore-baseline    go back to the rules of 07 Dec 2026 (tag baseline-2026-12-07)

A change is kept only if ALL of these hold:
  - only strategy_intraday.py changed, it passes the code rules (no files, network, orders, look-ahead)
  - main+risky P&L is better than the live rules on BOTH halves of the tuning days
    (by at least $50 per half), so it isn't just luck on one stretch
  - and not worse on the newest 15 trading days, which the tuning never sees (backtest.py hides
    them; the gate only says pass/fail on them)
  - the last kept change has been confirmed: it held up on 10 new trading days (watch). Until then
    no new change is kept, and the nightly run doesn't start Claude (run_improve.ps1)
  - at least 60 simulated trades, and the worst drawdown is not more than 25% deeper
  - at most 15 evaluations per night (trying hundreds of variations would only fit noise)
  - the US market is closed
Every kept change is a git commit tagged auto-<date>; nothing is pushed.
"""
import ast
import datetime as dt
import json
import shutil
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
STRATEGY = "strategy_intraday.py"
WORK = HERE / "lessons" / "improve"          # the Telegram message (Claude may read and edit lessons/)
DATA = HERE / "improve_data"                 # the gate's own record: Claude can read it, not edit it
HISTORY = DATA / "history.jsonl"
NIGHT = DATA / "tonight.json"
CONFIRM_DAYS = 10
BASELINE_TAG = "baseline-2026-12-07"
MAX_EVALS = 15
MIN_GAIN_PER_HALF = 50.0
MIN_TRADES = 60
MAX_DD_WORSE = 1.25
KYIV = ZoneInfo("Europe/Kyiv")

ALLOWED_IMPORTS = {"math", "datetime", "numpy", "pandas"}
FORBIDDEN_NAMES = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars",
                   "getattr", "setattr", "delattr", "input", "breakpoint", "exit", "quit"}
FILE_ATTRS = {"read_csv", "read_json", "read_pickle", "read_parquet", "read_excel", "read_sql", "read_html",
              "read_table", "read_fwf", "read_hdf", "read_feather", "to_csv", "to_json", "to_pickle",
              "to_parquet", "to_excel", "to_sql", "to_hdf", "to_feather", "to_clipboard", "to_html",
              "to_xml", "to_stata", "save", "savez", "savetxt", "load", "loadtxt", "genfromtxt",
              "fromfile", "tofile", "memmap", "DataSource"}
REQUIRED = {"indicator_frame", "row_values", "is_buy", "entry_limit", "stop_price", "on_bar", "is_sell"}


def git(*args, check=True):
    exe = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"
    r = subprocess.run([exe, *args], cwd=HERE, capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.rstrip()      # keep leading spaces: git status lines start with one


def today():
    return dt.datetime.now(KYIV).date().isoformat()


def _migrate():
    DATA.mkdir(exist_ok=True)
    for name in ("history.jsonl", "tonight.json"):
        old = WORK / name
        if old.exists() and not (DATA / name).exists():
            (DATA / name).write_text(old.read_text(encoding="utf-8"), encoding="utf-8")
            old.unlink()


_migrate()


def pending_change():
    """The last kept change that is neither undone nor confirmed yet (or None)."""
    hist = history()
    done = {h["commit"] for h in hist if h.get("status") in ("undone", "confirmed")}
    live = [h for h in hist if h.get("status") == "live" and h["commit"] not in done]
    last_live = [h for h in hist if h.get("status") == "live"]
    if live and last_live and live[-1] is last_live[-1]:
        return live[-1]
    return None


def night():
    try:
        n = json.loads(NIGHT.read_text(encoding="utf-8"))
        if n.get("date") == today():
            return n
    except (OSError, ValueError):
        pass
    return {"date": today(), "evals": 0, "results": [], "events": []}


def save_night(n):
    WORK.mkdir(parents=True, exist_ok=True)
    NIGHT.write_text(json.dumps(n, indent=1), encoding="utf-8")


def record(entry):
    WORK.mkdir(parents=True, exist_ok=True)
    with open(HISTORY, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def history():
    if not HISTORY.exists():
        return []
    return [json.loads(l) for l in HISTORY.read_text(encoding="utf-8").splitlines() if l.strip()]


def market_open():
    try:
        sys.path.insert(0, str(HERE))
        from alerts import market_session
        return market_session(dt.datetime.now(dt.timezone.utc))
    except Exception:       # noqa: BLE001 - if unsure, assume open (refuse)
        return True


# ---------------------------------------------------------------- checks
def changed_files():
    """Tracked files with uncommitted changes."""
    out = git("status", "--porcelain", "--untracked-files=no")
    return [l[3:].strip() for l in out.splitlines() if l.strip()]


def code_problems(path):
    src = Path(path).read_text(encoding="utf-8")
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [f"syntax error: {e}"]
    probs = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in ALLOWED_IMPORTS:
                    probs.append(f"import {a.name} is not allowed")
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
    missing = REQUIRED - names
    if missing:
        probs.append(f"missing functions: {', '.join(sorted(missing))}")
    return probs


def lookahead_problems(strategy):
    """indicator_frame rows must not change when later bars are added."""
    import backtest
    import numpy as np
    bars = backtest.load_bars(["AAPL", "TSLA", "KO"])
    probs = []
    for s, b in bars.items():
        b = b.iloc[-800:]
        full = strategy.indicator_frame(b)
        for cut in (300, 450, 600, 790):
            part = strategy.indicator_frame(b.iloc[:cut])
            a, c = part.iloc[-1], full.iloc[cut - 1]
            for k in part.columns:
                x, y = float(a[k]), float(c[k])
                if not (np.isnan(x) and np.isnan(y)) and abs(x - y) > 1e-6 * max(1.0, abs(x)):
                    probs.append(f"look-ahead: {k} at {b.index[cut - 1]} for {s} changes when later bars are added")
                    break
            if probs:
                return probs
    return probs


def sanity_problems(strategy):
    """Stops below the price, limits near it, no crash on real rows."""
    import backtest
    bars = backtest.load_bars(["AAPL", "NVDA"])
    cfg = backtest.bot_cfg("risky")
    for s, b in bars.items():
        f = strategy.indicator_frame(b.iloc[-500:])
        for t in f.index[-300::7]:
            v = strategy.row_values(f.loc[t], t)
            if v is None:
                continue
            strategy.is_buy(v, cfg)
            stop, lim = strategy.stop_price(v, cfg), strategy.entry_limit(v, cfg)
            if not 0 < stop < v["close"]:
                return [f"stop {stop} is not below the price {v['close']} ({s} {t})"]
            if not v["close"] * 0.995 <= lim <= v["close"] * 1.01:
                return [f"entry limit {lim} is more than 1% from the price {v['close']} ({s} {t})"]
            pos = {"entry": v["close"], "stop": stop, "qty": 1, "time": "10:00"}
            strategy.on_bar(pos, v, cfg)
            json.dumps(pos)
            sell, why = strategy.is_sell(v, pos, cfg)
            if not isinstance(sell, bool) or not isinstance(why, str):
                return ["is_sell must return (bool, str)"]
    return []


# ---------------------------------------------------------------- evaluation
def live_version_file(ref="HEAD"):
    tmp = WORK / f"live_{ref.replace('/', '_').replace('~', '_')}.py"
    WORK.mkdir(parents=True, exist_ok=True)
    tmp.write_text(git("show", f"{ref}:{STRATEGY}"), encoding="utf-8")
    return tmp


def combined(res, part):
    m, r = res["main"][part], res["risky"][part]
    return {"pnl": round(m["pnl"] + r["pnl"], 2), "trades": m["trades"] + r["trades"],
            "max_drawdown": round(m["max_drawdown"] + r["max_drawdown"], 2)}


def evaluate(n, count=True):
    import backtest
    if count:
        if n["evals"] >= MAX_EVALS:
            return {"pass": False, "reasons": [f"the limit of {MAX_EVALS} evaluations tonight is used up"]}
        n["evals"] += 1
    others = [f for f in changed_files() if f != STRATEGY]
    if others:
        return {"pass": False, "reasons": [f"files other than {STRATEGY} are changed: {', '.join(others)}"]}
    probs = code_problems(HERE / STRATEGY)
    if probs:
        return {"pass": False, "reasons": probs}
    cand = backtest.load_strategy(HERE / STRATEGY)
    probs = sanity_problems(cand) + lookahead_problems(cand)
    if probs:
        return {"pass": False, "reasons": probs}
    base = backtest.run(live_version_file(), update=False, quiet=True)
    new = backtest.run(HERE / STRATEGY, update=False, quiet=True)
    out = {"pass": True, "reasons": [], "period": new["risky"]["period"],
           "dev_period": new["risky"]["dev_period"]}
    for part in ("all", "first_half", "second_half", "dev", "dev_first", "dev_second", "holdout"):
        out[part] = {"live": combined(base, part), "new": combined(new, part)}
    out["by_bot"] = {b: {"live": base[b]["dev"], "new": new[b]["dev"]} for b in ("main", "risky")}
    for part in ("dev_first", "dev_second"):
        gain = out[part]["new"]["pnl"] - out[part]["live"]["pnl"]
        if gain < MIN_GAIN_PER_HALF:
            out["pass"] = False
            out["reasons"].append(f"{'first' if part == 'dev_first' else 'second'} half of the tuning days: "
                                  f"{gain:+.2f} vs the live rules (needs at least +{MIN_GAIN_PER_HALF:.0f})")
    if out["dev"]["new"]["trades"] < MIN_TRADES:
        out["pass"] = False
        out["reasons"].append(f"only {out['dev']['new']['trades']} trades (needs {MIN_TRADES})")
    if new["risky"]["holdout_start"]:
        if out["holdout"]["new"]["pnl"] < out["holdout"]["live"]["pnl"]:
            out["pass"] = False
            out["reasons"].append(f"worse than the live rules on the {backtest.HOLDOUT_DAYS} held-out newest days")
        out["holdout_ok"] = out["holdout"]["new"]["pnl"] >= out["holdout"]["live"]["pnl"]
    waiting = pending_change()
    if waiting:
        out["pass"] = False
        out["reasons"].append(f"the last kept change ({waiting.get('tag')}) is still being checked on live "
                              f"days; no new change until it is confirmed")
    dd_live, dd_new = out["dev"]["live"]["max_drawdown"], out["dev"]["new"]["max_drawdown"]
    if dd_new > max(dd_live * MAX_DD_WORSE, dd_live + 100):
        out["pass"] = False
        out["reasons"].append(f"worst drawdown {dd_new:.0f} vs {dd_live:.0f} live (more than 25% deeper)")
    return out


def show(res):
    if "all" not in res:
        print("REJECTED: " + "; ".join(res["reasons"]))
        return
    print(f"Backtest of the tuning days {res['dev_period']} (main + risky, $1/order commission, 0.02% slippage):")
    for part in ("dev", "dev_first", "dev_second"):
        l, w = res[part]["live"], res[part]["new"]
        print(f"  {part:11s} live {l['pnl']:+9.2f} ({l['trades']} trades, dd {l['max_drawdown']:.0f})   "
              f"new {w['pnl']:+9.2f} ({w['trades']} trades, dd {w['max_drawdown']:.0f})")
    for b, d in res["by_bot"].items():
        print(f"  {b:5s} live {d['live']['pnl']:+9.2f} win {d['live']['win_rate']}%   "
              f"new {d['new']['pnl']:+9.2f} win {d['new']['win_rate']}%")
    if "holdout_ok" in res:
        print(f"  held-out newest days: {'not worse - OK' if res['holdout_ok'] else 'WORSE - fails'} (numbers not shown)")
    print("PASSES the gate" if res["pass"] else "FAILS the gate: " + "; ".join(res["reasons"]))


# ---------------------------------------------------------------- commands
def cmd_prepare(n):
    import backtest
    if market_open():
        print("The US market is open: no changes now.")
        return 1
    others = [f for f in changed_files() if f != STRATEGY]
    if STRATEGY in changed_files():
        git("checkout", "--", STRATEGY)
        print(f"Undid a leftover uncommitted edit of {STRATEGY}.")
    if others:
        print(f"Files other than {STRATEGY} have uncommitted changes ({', '.join(others)}); "
              "the gate won't commit anything tonight until a person commits or undoes them.")
        n["events"].append("blocked: other uncommitted files")
        return 1
    backtest.update_cache(backtest.universe())
    print(f"Live rules: {git('log', '-1', '--format=%h %s', '--', STRATEGY)}")
    print(f"{MAX_EVALS - n['evals']} evaluations left tonight.")
    return 0


def cmd_evaluate(n):
    res = evaluate(n)
    n["results"].append({"time": dt.datetime.now(KYIV).strftime("%H:%M"), "pass": res["pass"],
                         "reasons": res["reasons"],
                         "all": res.get("all"), "first_half": res.get("first_half"),
                         "second_half": res.get("second_half")})
    show(res)
    print(f"({MAX_EVALS - n['evals']} evaluations left tonight)")
    return 0 if res["pass"] else 1


def cmd_apply(n, summary):
    if market_open():
        print("The US market is open: no changes now.")
        return 1
    if STRATEGY not in changed_files():
        print(f"{STRATEGY} is unchanged: nothing to apply.")
        return 1
    res = evaluate(n, count=False)
    show(res)
    entry = {"date": today(), "summary": summary, "pass": res["pass"], "reasons": res["reasons"],
             "all": res.get("all"), "first_half": res.get("first_half"), "second_half": res.get("second_half")}
    if not res["pass"]:
        git("checkout", "--", STRATEGY)
        entry["status"] = "rejected"
        record(entry)
        n["events"].append(f"rejected: {summary}")
        print("Not kept: the edit was undone.")
        return 1
    tag = f"auto-{today()}"
    if tag in git("tag", "--list", tag):
        tag += dt.datetime.now(KYIV).strftime("-%H%M")
    a, s1, s2 = res["all"], res["first_half"], res["second_half"]
    msg = (f"Auto-improve {today()}: {summary}\n\n"
           f"Backtest {res['period']} (main + risky): {a['live']['pnl']:+.2f} -> {a['new']['pnl']:+.2f}; "
           f"first half {s1['live']['pnl']:+.2f} -> {s1['new']['pnl']:+.2f}, "
           f"second half {s2['live']['pnl']:+.2f} -> {s2['new']['pnl']:+.2f}.\n"
           f"Kept by improve_gate.py. Undo: python improve_gate.py undo\n\n"
           f"Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>")
    git("add", STRATEGY)
    git("commit", "-q", "-m", msg)
    git("tag", tag)
    entry.update(status="live", commit=git("rev-parse", "--short", "HEAD"), tag=tag)
    record(entry)
    n["events"].append(f"kept: {summary} ({tag})")
    print(f"KEPT and live from the next trading day: commit {entry['commit']}, tag {tag}.")
    return 0


def cmd_discard(n):
    if STRATEGY in changed_files():
        git("checkout", "--", STRATEGY)
        print("Edit undone.")
    return 0


def revert_last(reason, n=None):
    hist = history()
    undone = {h["commit"] for h in hist if h.get("status") == "undone"}
    live = [h for h in hist if h.get("status") == "live" and h["commit"] not in undone]
    if not live:
        print("No kept change to undo.")
        return 1
    last = live[-1]
    if changed_files():
        git("checkout", "--", STRATEGY)
    git("revert", "--no-edit", last["commit"])
    record({"date": today(), "status": "undone", "commit": last["commit"], "tag": last.get("tag"),
            "summary": last["summary"], "reason": reason})
    if n is not None:
        n["events"].append(f"undone: {last['summary']} ({reason})")
    print(f"Undid {last.get('tag')} ({last['summary']}): {reason}")
    return 0


def cmd_watch(n):
    """Judge the last kept change on the days since it went live, on fresh real prices."""
    import backtest
    last = pending_change()
    if not last:
        print("No kept change waiting for confirmation.")
        return 0
    # errors from the rules in the live bot's logs since the change -> undo at once
    errors = 0
    for log in (HERE / "logs").glob("intraday-*.log"):
        if log.stem[9:] >= last["date"]:
            errors += log.read_text(encoding="utf-8", errors="replace").count("WARNING: strategy_intraday")
    if errors:
        return revert_last(f"the new rules caused {errors} errors in the live bot", n)
    start = (dt.date.fromisoformat(last["date"]) + dt.timedelta(days=1)).isoformat()
    new = backtest.run(HERE / STRATEGY, start=start, update=False, quiet=True)
    before = backtest.run(live_version_file(f"{last['commit']}~1"), start=start, update=False, quiet=True)
    days = new["risky"]["all"]["days"]
    diff = combined(new, "all")["pnl"] - combined(before, "all")["pnl"]
    print(f"Last change {last.get('tag')} ({last['summary']}): {days} trading days since, "
          f"{diff:+.2f} vs the rules before it.")
    n["events"].append(f"watch: {last.get('tag')} {diff:+.2f} over {days} days")
    if days >= 3 and diff < -MIN_GAIN_PER_HALF:
        return revert_last(f"it did {diff:+.2f} worse than the rules before it over {days} new days", n)
    if days >= CONFIRM_DAYS:
        if diff >= 0:
            record({"date": today(), "status": "confirmed", "commit": last["commit"], "tag": last.get("tag"),
                    "summary": last["summary"], "reason": f"{diff:+.2f} vs the rules before it over {days} new days"})
            n["events"].append(f"confirmed: {last['summary']} ({diff:+.2f} over {days} days)")
            print(f"CONFIRMED {last.get('tag')}: {diff:+.2f} over {days} new days. New changes can be kept again.")
            return 0
        return revert_last(f"it didn't hold up: {diff:+.2f} vs the rules before it over {days} new days", n)
    n["waiting"] = {"tag": last.get("tag"), "days": days, "diff": round(diff, 2)}
    return 0


def cmd_status():
    last = pending_change()
    if not last:
        print("No kept change waiting for confirmation: new changes can be tried.")
        return 0
    print(f"Waiting: {last.get('tag')} ({last['summary']}) needs {CONFIRM_DAYS} new trading days "
          "without doing worse before another change can be kept.")
    return 3


def cmd_finish(n):
    if STRATEGY in changed_files():
        git("checkout", "--", STRATEGY)
        n["events"].append("an unapplied edit was undone")
    lines = [f"Tradebot nightly improvement ({dt.datetime.now(KYIV):%a %d %b})"]
    kept = [h for h in history() if h.get("date") == today() and h.get("status") == "live"]
    gone = [h for h in history() if h.get("date") == today() and h.get("status") == "undone"]
    rej = [h for h in history() if h.get("date") == today() and h.get("status") == "rejected"]
    for h in gone:
        lines.append(f"Undid an earlier change: {h['summary']} ({h['reason']}).")
    for h in kept:
        a, s1, s2 = h["all"], h["first_half"], h["second_half"]
        lines.append(f"New rule live tomorrow: {h['summary']}")
        lines.append(f"Backtest, both bots: {a['live']['pnl']:+.0f} -> {a['new']['pnl']:+.0f} $ "
                     f"(first half {s1['live']['pnl']:+.0f} -> {s1['new']['pnl']:+.0f}, "
                     f"second half {s2['live']['pnl']:+.0f} -> {s2['new']['pnl']:+.0f}).")
    w = n.get("waiting")
    if not kept and w:
        lines.append(f"No new rule tried tonight: the last change ({w['tag']}) is being checked on live days "
                     f"({w['days']} of {CONFIRM_DAYS}, {w['diff']:+.0f} $ vs the rules before it so far).")
    elif not kept:
        lines.append(f"No rule change tonight (evaluations: {n['evals']}; none passed the safety gate).")
    for h in [h for h in history() if h.get("date") == today() and h.get("status") == "confirmed"]:
        lines.append(f"Confirmed on live days: {h['summary']} ({h['reason']}).")
    for h in rej:
        lines.append(f"Tried and rejected: {h['summary']}")
    lines.append("Undo the last change: tell Claude \"undo the last auto change\".")
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / f"telegram-{today()}.txt").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0


def cmd_history():
    for h in history():
        print(f"{h['date']} {h.get('status', '?'):8s} {h.get('tag') or '':22s} {h['summary']}"
              + (f" - {h['reason']}" if h.get("reason") else ""))
    return 0


def cmd_restore_baseline():
    if changed_files():
        print("There are uncommitted changes; commit or undo them first.")
        return 1
    (HERE / STRATEGY).write_text(git("show", f"{BASELINE_TAG}:{STRATEGY}"), encoding="utf-8")
    if STRATEGY not in changed_files():
        print("The rules are already the baseline.")
        return 0
    git("add", STRATEGY)
    git("commit", "-q", "-m", f"Restore the intraday rules of {BASELINE_TAG}\n\n"
        "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>")
    record({"date": today(), "status": "baseline", "summary": f"restored {BASELINE_TAG}"})
    print(f"Restored the rules of {BASELINE_TAG}.")
    return 0


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    cmd = sys.argv[1]
    n = night()
    try:
        if cmd == "prepare":
            return cmd_prepare(n)
        if cmd == "evaluate":
            return cmd_evaluate(n)
        if cmd == "apply":
            return cmd_apply(n, " ".join(sys.argv[2:]).strip() or "no summary given")
        if cmd == "discard":
            return cmd_discard(n)
        if cmd == "watch":
            return cmd_watch(n)
        if cmd == "finish":
            return cmd_finish(n)
        if cmd == "history":
            return cmd_history()
        if cmd == "status":
            return cmd_status()
        if cmd == "undo":
            return revert_last("undone by the user", n)
        if cmd == "restore-baseline":
            return cmd_restore_baseline()
        print(__doc__)
        return 2
    finally:
        save_night(n)


if __name__ == "__main__":
    sys.exit(main())
