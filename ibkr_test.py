"""
ibkr_test.py - checks that Python can talk to IB Gateway (paper). Places NO orders.

Before running:
  1. IB Gateway is open and logged in with your PAPER account.
  2. pip install ib_async yfinance
Run:  python ibkr_test.py
"""
import sys
from ib_async import IB

HOST, PORT = "127.0.0.1", 4002      # 4002 = IB Gateway PAPER port (live is 4001 - never used here)

ib = IB()
try:
    ib.connect(HOST, PORT, clientId=1, timeout=15, readonly=True)
except Exception as e:
    sys.exit(f"Could not connect to IB Gateway on port {PORT}: {e}\n"
             "Is IB Gateway open, logged in to the PAPER account, with API port 4002?")

accounts = ib.managedAccounts()
print("Connected. Accounts:", accounts)
if not accounts or not all(a.startswith("DU") for a in accounts):
    ib.disconnect()
    sys.exit("This does not look like a paper account (paper account IDs start with 'DU'). Stopping.")

summary = {v.tag: v.value for v in ib.accountSummary(accounts[0])
           if v.tag in ("NetLiquidation", "TotalCashValue", "BuyingPower")}
print("Account summary:", summary)
print("Open positions:", [(p.contract.symbol, p.position, p.avgCost) for p in ib.positions()] or "none")

try:
    import yfinance as yf
    price = yf.Ticker("AAPL").history(period="1d")["Close"].iloc[-1]
    print(f"Price check via Yahoo Finance: AAPL last close {price:.2f}")
except Exception as e:
    print("Yahoo Finance price check failed (install with: pip install yfinance):", e)

ib.disconnect()
print("All good - IBKR connection works.")
