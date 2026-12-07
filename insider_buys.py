"""
insider_buys.py - open-market stock purchases by company insiders (officers, directors, 10% owners)
of S&P 500 companies, from the SEC's public Form 4 filings (EDGAR). Read-only, free, no API key.

Insiders must report a trade within 2 business days. Purchases with their own money (transaction
code P) are the interesting ones: they sell for many reasons, but buy for one. Several insiders
buying the same stock within a month (a "cluster") has historically been one of the better public
signals.

Writes lessons/market/:
  insider_buys.csv        every purchase found (grows every night)
  insider_clusters.json   stocks with notable buying in the last 30 days (read by the hourly analysis)
  insider_seen.txt        filings already read, so each night only reads new ones

Usage:  python insider_buys.py [--days 3]      (look back this many days of filings; 30 for a first fill)
"""
import argparse
import csv
import datetime as dt
import io
import json
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
OUT = HERE / "lessons" / "market"
BUYS = OUT / "insider_buys.csv"
SEEN = OUT / "insider_seen.txt"
CLUSTERS = OUT / "insider_clusters.json"
# The SEC asks automated clients to identify themselves; a generic name, no personal details.
HEADERS = {"User-Agent": "tradebot-paper-research/1.0 (personal research script)"}
FIELDS = ["filing_date", "trade_date", "symbol", "owner", "role", "shares", "price", "value", "accession"]
PAUSE = 0.12                     # stay under the SEC's limit of 10 requests a second


def get(url):
    for attempt in range(3):
        time.sleep(PAUSE)
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            if r.status_code == 200:
                return r
            if r.status_code in (429, 503):
                time.sleep(5 * (attempt + 1))
                continue
            return None
        except requests.RequestException:
            time.sleep(2)
    return None


def companies():
    cache = OUT / "sp500.csv"
    if not cache.exists():
        import market_study
        market_study.constituents()
    rows = csv.DictReader(io.StringIO(cache.read_text(encoding="utf-8")))
    return [(r["Symbol"].replace(".", "-"), int(r["CIK"])) for r in rows if r.get("CIK", "").strip()]


def text(node, path):
    el = node.find(path)
    return (el.text or "").strip() if el is not None and el.text else ""


def parse_form4(xml, symbol, filing_date, accession):
    root = ET.fromstring(xml)
    owners, roles = [], []
    for o in root.findall("reportingOwner"):
        owners.append(text(o, "reportingOwnerId/rptOwnerName"))
        rel = o.find("reportingOwnerRelationship")
        if rel is not None:
            if text(rel, "isOfficer") in ("1", "true"):
                roles.append(text(rel, "officerTitle") or "officer")
            if text(rel, "isDirector") in ("1", "true"):
                roles.append("director")
            if text(rel, "isTenPercentOwner") in ("1", "true"):
                roles.append("10% owner")
    out = []
    for t in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        if text(t, "transactionCoding/transactionCode") != "P":
            continue
        try:
            shares = float(text(t, "transactionAmounts/transactionShares/value") or 0)
            price = float(text(t, "transactionAmounts/transactionPricePerShare/value") or 0)
        except ValueError:
            continue
        if shares <= 0 or price <= 0:
            continue
        out.append({"filing_date": filing_date, "trade_date": text(t, "transactionDate/value"),
                    "symbol": symbol, "owner": "; ".join(owners)[:80], "role": ", ".join(dict.fromkeys(roles))[:60],
                    "shares": round(shares), "price": round(price, 2), "value": round(shares * price),
                    "accession": accession})
    return out


def clusters(rows, today):
    """Stocks with notable insider buying in the last 30 days."""
    since = (today - dt.timedelta(days=30)).isoformat()
    by = {}
    for r in rows:
        if r["filing_date"] >= since:
            b = by.setdefault(r["symbol"], {"insiders": set(), "value": 0, "buys": 0, "last": ""})
            b["insiders"].add(r["owner"])
            b["value"] += float(r["value"])
            b["buys"] += 1
            b["last"] = max(b["last"], r["filing_date"])
    out = []
    for s, b in by.items():
        strength = ("cluster" if len(b["insiders"]) >= 2 else "large" if b["value"] >= 250_000 else "single")
        out.append({"symbol": s, "insiders": len(b["insiders"]), "total_value": round(b["value"]),
                    "buys": b["buys"], "last_filing": b["last"], "strength": strength})
    order = {"cluster": 0, "large": 1, "single": 2}
    return sorted(out, key=lambda x: (order[x["strength"]], -x["total_value"]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=3, help="look back this many days of filings")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    today = dt.date.today()
    since = (today - dt.timedelta(days=args.days)).isoformat()
    seen = set(SEEN.read_text(encoding="utf-8").split()) if SEEN.exists() else set()
    rows = list(csv.DictReader(open(BUYS, encoding="utf-8"))) if BUYS.exists() else []
    new_rows, read, failed = [], 0, 0

    for symbol, cik in companies():
        r = get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
        if r is None:
            failed += 1
            continue
        recent = r.json().get("filings", {}).get("recent", {})
        for form, fdate, acc, doc in zip(recent.get("form", []), recent.get("filingDate", []),
                                         recent.get("accessionNumber", []), recent.get("primaryDocument", [])):
            if fdate < since:
                break                                   # newest first
            if form != "4" or acc in seen:
                continue
            raw = doc.split("/")[-1]                    # the XML, not the xsl-rendered page
            x = get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{raw}")
            seen.add(acc)
            read += 1
            if x is None:
                failed += 1
                continue
            try:
                new_rows += parse_form4(x.content, symbol, fdate, acc)
            except ET.ParseError:
                failed += 1

    rows += new_rows
    with open(BUYS, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    SEEN.write_text("\n".join(sorted(seen)), encoding="utf-8")
    cl = clusters(rows, today)
    CLUSTERS.write_text(json.dumps({"updated": today.isoformat(), "window_days": 30, "stocks": cl}, indent=1),
                        encoding="utf-8")

    print(f"Read {read} new Form 4 filings since {since} ({failed} failed): {len(new_rows)} insider purchases.")
    for r in new_rows:
        print(f"  {r['filing_date']} {r['symbol']:6s} {r['role'][:30]:30s} {r['shares']:>9,} sh @ {r['price']:.2f} = ${r['value']:,}")
    print("Notable buying in the last 30 days: " +
          (", ".join(f"{c['symbol']} ({c['strength']}, {c['insiders']} insiders, ${c['total_value']:,})"
                     for c in cl if c["strength"] != "single") or "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
