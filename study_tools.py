"""
study_tools.py - the study hour's only command. Claude writes research scripts in research/ and runs
them through this tool, which checks them first and watches what they touch.

  python study_tools.py time                    minutes left in this study session
  python study_tools.py run research/<name>.py  check the script, then run it (max 10 minutes)
  python study_tools.py data                    what data research scripts can use

A research script may only import: pandas, numpy, scipy, math, statistics, datetime, json,
collections, itertools, functools, yfinance, research_lib, market_study, backtest, strategy_intraday.
It may not open or write files (save results with research_lib.save), start processes, use sockets,
or touch IBKR. After each run, any change to the bots' code, config, state, ledger or watchlists is
undone and reported.
"""
import ast
import datetime as dt
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SESSION = HERE / "lessons" / "study" / "session.json"
ALLOWED = {"pandas", "numpy", "scipy", "math", "statistics", "datetime", "json", "collections",
           "itertools", "functools", "yfinance", "research_lib", "market_study", "backtest",
           "strategy_intraday", "warnings"}
FORBIDDEN_NAMES = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars",
                   "getattr", "setattr", "delattr", "input", "breakpoint", "exit", "quit"}
FORBIDDEN_ATTRS = {"to_csv", "to_json", "to_pickle", "to_parquet", "to_excel", "to_sql", "to_hdf",
                   "to_feather", "to_clipboard", "to_html", "to_xml", "to_stata", "write_text",
                   "write_bytes", "unlink", "rmdir", "mkdir", "touch", "chmod", "rename", "system",
                   "popen", "remove", "save", "savez", "savetxt", "tofile", "update_cache", "main",
                   "constituents", "download"}
# research_lib.save is the one allowed writer; market_study.download is replaced by research_lib.load_daily
ALLOWED_CALLS = {("rl", "save"), ("research_lib", "save")}
PROTECTED = ["config.json", "config_risky.json", "fills_ledger.csv", "watchlist.json", "watchlist_risky.json",
             "state_ibkr.json", "state_intraday.json", "state_risky_swing.json", "state_risky_intraday.json",
             "trades_log.csv", "trades_log_risky.csv", "equity_log.csv", "equity_log_risky.csv"]


def remaining():
    try:
        s = json.loads(SESSION.read_text(encoding="utf-8-sig"))
        end = dt.datetime.fromisoformat(s["deadline"])
        return max(0.0, (end - dt.datetime.now()).total_seconds() / 60)
    except (OSError, ValueError, KeyError):
        return 0.0


def problems(path):
    try:
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    except SyntaxError as e:
        return [f"syntax error: {e}"]
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [f"import {a.name} is not allowed" for a in node.names if a.name.split(".")[0] not in ALLOWED]
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] not in ALLOWED or node.level:
                out.append(f"from {node.module} import is not allowed")
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            out.append(f"'{node.id}' is not allowed")
        elif isinstance(node, ast.Attribute):
            owner = node.value.id if isinstance(node.value, ast.Name) else None
            if node.attr.startswith("__") or (node.attr in FORBIDDEN_ATTRS and (owner, node.attr) not in ALLOWED_CALLS):
                out.append(f"'.{node.attr}' is not allowed (save results with research_lib.save)")
    return out


def fingerprint():
    out = {}
    for name in PROTECTED:
        p = HERE / name
        out[name] = hashlib.sha1(p.read_bytes()).hexdigest() if p.exists() else None
    return out


def git(*args):
    exe = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"
    return subprocess.run([exe, *args], cwd=HERE, capture_output=True, text=True).stdout.rstrip()


def cmd_run(script):
    path = (HERE / script).resolve()
    if path.parent != (HERE / "research").resolve() or path.suffix != ".py" or not path.exists():
        print("Only scripts directly in research/ can be run, e.g. research/insider_returns.py")
        return 2
    probs = problems(path)
    if probs:
        print("Not run - the script breaks the research rules:\n  " + "\n  ".join(dict.fromkeys(probs)))
        return 2
    left = remaining()
    if left < 2:
        print("The study session is over (less than 2 minutes left).")
        return 2
    before_git, before = git("status", "--porcelain", "--untracked-files=no"), fingerprint()
    try:
        r = subprocess.run([sys.executable, str(path)], cwd=HERE, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=min(600, (left - 1) * 60),
                           env={**__import__("os").environ, "PYTHONPATH": str(HERE), "PYTHONIOENCODING": "utf-8"})
        text, code = (r.stdout + ("\n" + r.stderr if r.stderr.strip() else "")), r.returncode
    except subprocess.TimeoutExpired:
        text, code = "Stopped: the script ran longer than 10 minutes (or past the session's end).", 1
    after_git = git("status", "--porcelain", "--untracked-files=no")
    if after_git != before_git:
        new = [l[3:] for l in after_git.splitlines() if l not in before_git.splitlines()]
        if new:
            git("checkout", "--", *new)
        text += f"\nVIOLATION: the script changed tracked files ({', '.join(new)}); they were restored."
    changed = [k for k, v in fingerprint().items() if before.get(k) != v]
    if changed:
        text += f"\nVIOLATION: the script changed {', '.join(changed)}. Report this to the user."
    print(text[-20000:] if len(text) > 20000 else text)
    print(f"\n({remaining():.0f} minutes left in this session)")
    return code


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    if sys.argv[1] == "time":
        print(f"{remaining():.0f} minutes left in this study session")
        return 0
    if sys.argv[1] == "run" and len(sys.argv) == 3:
        return cmd_run(sys.argv[2])
    if sys.argv[1] == "data":
        import research_lib
        print(research_lib.__doc__)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
