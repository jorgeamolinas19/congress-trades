"""Watchlist: independent stock picks analyzed by the agent desk.

    python -m congress.watchlist                # show current watchlist
    python -m congress.watchlist add AAPL MSFT  # add tickers
    python -m congress.watchlist remove AAPL    # remove
    python -m congress.watchlist scan           # auto-discover momentum stocks

The watchlist lives at data/watchlist.json. Each entry is a ticker with an
optional note and source. The daily pipeline analyzes watchlist stocks alongside
congressional signals, using the same TradingAgents infrastructure but tagged
with source="watchlist" so the UI can separate them.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import prices
from .config import ROOT

WATCHLIST_PATH = ROOT / "data" / "watchlist.json"
MAX_SCAN_RESULTS = 20


def load() -> list[dict]:
    if WATCHLIST_PATH.exists():
        return json.loads(WATCHLIST_PATH.read_text(encoding="utf-8"))
    return []


def save(entries: list[dict]) -> None:
    WATCHLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    WATCHLIST_PATH.write_text(json.dumps(entries, indent=2), encoding="utf-8")


def add(tickers: list[str], note: str = "", source: str = "manual") -> list[dict]:
    entries = load()
    existing = {e["ticker"] for e in entries}
    for t in tickers:
        t = t.upper().strip()
        if t and t not in existing:
            entries.append({"ticker": t, "note": note, "source": source,
                            "added": pd.Timestamp.now().strftime("%Y-%m-%d")})
            existing.add(t)
    save(entries)
    return entries


def remove(tickers: list[str]) -> list[dict]:
    drop = {t.upper().strip() for t in tickers}
    entries = [e for e in load() if e["ticker"] not in drop]
    save(entries)
    return entries


def as_rows(entries: list[dict] | None = None) -> list[dict]:
    """Convert watchlist entries into the row format analyze() expects."""
    entries = entries if entries is not None else load()
    return [{"ticker": e["ticker"], "member": "watchlist", "side": "buy",
             "asset_class": "Stock", "score": 0.5, "source": "watchlist",
             "rec": "watch", "amount_raw": "watchlist",
             "reasons": [e.get("note") or "On your watchlist"]}
            for e in entries]


def scan_momentum(n: int = MAX_SCAN_RESULTS) -> list[dict]:
    """Find stocks with strong recent momentum from the S&P 500.
    Returns tickers sorted by 1-month return, with basic stats."""
    sp500 = _sp500_tickers()
    if not sp500:
        return []
    # Download recent prices for the universe
    import yfinance as yf
    tickers_str = " ".join(sp500[:100])  # top 100 by market cap (yfinance limit)
    try:
        data = yf.download(tickers_str, period="3mo", progress=False, threads=True)["Close"]
    except Exception:
        return []
    if data.empty:
        return []

    results = []
    for col in data.columns:
        s = data[col].dropna()
        if len(s) < 20:
            continue
        ret_1m = float(s.iloc[-1] / s.iloc[-21] - 1) if len(s) >= 21 else 0
        ret_3m = float(s.iloc[-1] / s.iloc[0] - 1)
        # Simple momentum score: weight recent returns more
        score = ret_1m * 0.6 + ret_3m * 0.4
        # Skip if negative momentum
        if score <= 0:
            continue
        # Drawdown in the window
        peak = np.maximum.accumulate(s.values)
        dd = float(np.min(s.values / peak - 1))
        results.append({"ticker": str(col), "ret_1m": round(ret_1m, 4),
                         "ret_3m": round(ret_3m, 4), "score": round(score, 4),
                         "drawdown": round(dd, 4), "price": round(float(s.iloc[-1]), 2)})

    results.sort(key=lambda x: -x["score"])
    return results[:n]


def _sp500_tickers() -> list[str]:
    """Get S&P 500 tickers from Wikipedia."""
    try:
        tables = pd.read_html("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", match="Symbol")
        return sorted(tables[0]["Symbol"].str.replace(".", "-", regex=False).tolist())
    except Exception:
        # Fallback: a small set of major tickers
        return ["AAPL", "MSFT", "AMZN", "NVDA", "GOOGL", "META", "TSLA", "BRK-B",
                "UNH", "JNJ", "JPM", "V", "PG", "XOM", "HD", "MA", "CVX", "MRK",
                "ABBV", "LLY", "PEP", "KO", "COST", "AVGO", "MCD", "WMT", "CSCO",
                "TMO", "ACN", "ABT", "CRM", "DHR", "LIN", "NKE", "TXN", "AMD",
                "PM", "NEE", "UPS", "RTX", "LOW", "ORCL", "INTC", "QCOM", "AMAT",
                "BA", "GS", "CAT", "BLK", "SYK"]


def main(argv: list[str]) -> None:
    cmd = argv[0] if argv else "show"
    if cmd == "add" and len(argv) > 1:
        note = ""
        tickers = []
        for a in argv[1:]:
            if a.startswith("--note="):
                note = a.split("=", 1)[1]
            else:
                tickers.append(a)
        entries = add(tickers, note=note)
        print(f"Watchlist: {len(entries)} stocks")
        for e in entries:
            print(f"  {e['ticker']:6s}  {e.get('note', '')}")
    elif cmd == "remove" and len(argv) > 1:
        entries = remove(argv[1:])
        print(f"Watchlist: {len(entries)} stocks")
    elif cmd == "scan":
        n = int(argv[1]) if len(argv) > 1 else MAX_SCAN_RESULTS
        print(f"Scanning S&P 500 for momentum stocks (top {n})...")
        results = scan_momentum(n)
        if not results:
            print("  No results (check internet connection)")
            return
        print(f"{'Ticker':8s} {'1m':>8s} {'3m':>8s} {'Score':>8s} {'DD':>8s} {'Price':>8s}")
        for r in results:
            print(f"{r['ticker']:8s} {r['ret_1m']:>+7.1%} {r['ret_3m']:>+7.1%} {r['score']:>8.4f} {r['drawdown']:>+7.1%} ${r['price']:>7.2f}")
        print(f"\nTo add the top picks: python -m congress.watchlist add {' '.join(r['ticker'] for r in results[:5])}")
    else:
        entries = load()
        if not entries:
            print("Watchlist is empty. Add stocks with: python -m congress.watchlist add AAPL MSFT")
            return
        print(f"Watchlist: {len(entries)} stocks")
        for e in entries:
            print(f"  {e['ticker']:6s}  added {e.get('added', '?')}  {e.get('note', '')}")


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])
