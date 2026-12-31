"""Daily update: new filings, fresh prices and news, rebuilt site data and picks.

    python -m congress.daily

Run by .github/workflows/daily.yml. Filing and price caches persist between
runs (GitHub Actions cache), so a normal day only downloads what is new.
The full study (factor regressions, figures) is refreshed once a month,
when the Ken French factor files publish a new month.
"""
from __future__ import annotations

import time

import pandas as pd

from . import agents, clean, dataset, intraday, notify, options, other_assets, prices, recs, scrape_house, scrape_senate, site_data, study, watchlist
from .config import PROCESSED
from .factors import load_factors


def step(name, fn, *a, **k):
    t = time.time()
    print(f"==> {name}", flush=True)
    out = fn(*a, **k)
    print(f"    done in {time.time() - t:.0f}s", flush=True)
    return out


def main() -> None:
    # Scraping can fail when the Senate/House sites block datacenter IPs;
    # the rest of the pipeline still works from cached filings.
    for name, fn in [("Senate filings", scrape_senate.run), ("House filings", scrape_house.run)]:
        try:
            step(name, fn)
        except Exception as e:  # noqa: BLE001
            print(f"    {name} failed ({type(e).__name__}: {e}); continuing with cached filings", flush=True)
    step("Clean trades", clean.build)
    stage1 = pd.read_parquet(PROCESSED / "trades_stage1.parquet")
    syms = sorted(set(stage1.ticker.map(prices.yf_symbol)) | {"SPY"})
    sp500 = list(watchlist.sp500().symbol)
    step("Prices for new tickers", prices.download, sorted(set(syms) | set(sp500)), threads=2)
    step("Price-side filters", dataset.build)

    # Fresh prices for anything traded in the last ~13 months, plus any symbol in
    # an open paper-trading position (dividend adjustments rescale history).
    t = pd.read_parquet(PROCESSED / "trades.parquet")
    active = t[t.filing_date > pd.Timestamp.today() - pd.Timedelta(days=400)].symbol
    try:
        state = agents.load_state()
        active_syms = set(active)
        for d in state.get("decisions", []):
            if d.get("symbol"):
                active_syms.add(d["symbol"])
        # Include watchlist tickers in price refresh
        for w in watchlist.load():
            active_syms.add(prices.yf_symbol(w["ticker"]))
        active = pd.Series(sorted(active_syms))
    except Exception:  # noqa: BLE001
        pass
    n = step("Refresh active prices", prices.refresh, sorted(set(active) | set(sp500) | {"SPY"}))
    print(f"    {n} symbols refreshed", flush=True)

    step("Non-stock trades", other_assets.build)

    # New factor month -> rerun the study (regressions, robustness) for the public pages.
    # The Ken French server is slow and sometimes unreachable; the cached file is fine for a day.
    old_end = load_factors().index.max()
    try:
        new_end = step("Factor data", load_factors, refresh=True).index.max()
    except Exception as e:  # noqa: BLE001
        print(f"    factor refresh failed ({type(e).__name__}); keeping cached factors through {old_end.date()}", flush=True)
        new_end = old_end
    if new_end > old_end:
        step("Study (new factor month)", study.main)

    step("Site data", site_data.main)
    out = step("Picks", recs.build, asof=pd.Timestamp.today().normalize())
    print(f"    picks as of {out['asof']}: {out['counts']} (validated={out['model']['validated']})", flush=True)

    # Before the agents, so they can review the new ideas.
    try:
        res = step("Options desk", options.run_daily)
        print(f"    {res}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"    options desk failed ({type(e).__name__}: {e}); the rest of the update is unaffected", flush=True)

    try:
        res = step("Day-trading test", intraday.run_daily)
        print(f"    {res}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"    day-trading test failed ({type(e).__name__}: {e}); the rest of the update is unaffected", flush=True)

    # The agent desk is optional and paid; whatever goes wrong there must not stop the update.
    try:
        res = step("Agent desk (paper trading)", agents.run_daily, out)
        print(f"    {res}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"    agent desk failed ({type(e).__name__}: {e}); the rest of the update is unaffected", flush=True)

    try:
        step("Email notification", notify.main)
    except Exception as e:  # noqa: BLE001
        print(f"    notification failed ({type(e).__name__}: {e}); non-critical", flush=True)


if __name__ == "__main__":
    main()
