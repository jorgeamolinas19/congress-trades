"""Day-trading test: two fixed rules scored on real 5-minute prices. No LLM calls.

    python -m congress.intraday

Both rules use only what was known at each moment, open and close the same day,
and are scored after the close, so nothing has to run during market hours.

  opening_range  The 20 S&P 500 stocks with the most unusual volume in the first five
                 minutes. If that bar rose, buy a break above its high; if it fell,
                 short a break below its low. Stop at the other end of the bar.
  last_half_hour SPY and QQQ: trade 15:30 to the close in the direction of the move
                 from yesterday's close to 10:00.

Days before LIVE_FROM are a replay; days from it on are the live test. The rules,
costs and pass mark were fixed before any result was seen: change one and the live
record must restart. Results are per dollar set aside, without borrowing.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from . import watchlist
from .config import ROOT

OUT = ROOT / "web" / "public" / "picks" / "intraday.json"
LIVE_FROM = "2026-12-31"
ETFS = ["SPY", "QQQ"]
PICKS, VOL_DAYS, MIN_PRICE = 20, 14, 5.0
COST = {"opening_range": 0.0005, "last_half_hour": 0.0001}   # each way: half the spread plus slippage
MIN_LIVE_DAYS, MIN_T = 20, 2.0
RULES = {
    "opening_range": ("Opening breakout", "Trades the 20 S&P 500 stocks with the most unusual volume in the first five minutes, "
                                          "in the direction they break. Out by the close."),
    "last_half_hour": ("Last half hour", "Trades SPY and QQQ from 3:30 pm to the close, in the direction of the morning's move."),
}


def fetch(symbols: list[str]) -> dict[str, pd.DataFrame]:
    """{symbol: 5-minute bars in New York time} for the last 60 days."""
    import yfinance as yf
    out = {}
    for i in range(0, len(symbols), 100):
        d = yf.download(symbols[i:i + 100], period="60d", interval="5m", auto_adjust=False, progress=False, threads=4,
                        group_by="ticker")
        d.index = d.index.tz_convert("America/New_York")
        for s in d.columns.get_level_values(0).unique():
            x = d[s][["Open", "High", "Low", "Close", "Volume"]].dropna()
            if len(x):
                out[s] = x
    return out


def opening_trade(day: pd.DataFrame) -> dict | None:
    """The breakout trade for one stock-day, or None if it never triggered."""
    first, rest = day.iloc[0], day.iloc[1:]
    side = int(np.sign(first.Close - first.Open))
    if side == 0 or rest.empty:
        return None
    trigger, stop = (first.High, first.Low) if side > 0 else (first.Low, first.High)
    hit = (rest.High > trigger) if side > 0 else (rest.Low < trigger)
    if not hit.any():
        return None
    live = rest.loc[hit.idxmax():]
    entry = max(trigger, live.Open.iloc[0]) if side > 0 else min(trigger, live.Open.iloc[0])
    # A bar that touches both levels counts as stopped: the order inside a bar is unknown.
    stopped = (live.Low <= stop) if side > 0 else (live.High >= stop)
    if stopped.any():
        bar = live.loc[stopped.idxmax()]
        gapped = stopped.idxmax() != live.index[0]
        out = (min(stop, bar.Open) if side > 0 else max(stop, bar.Open)) if gapped else stop
    else:
        out = live.Close.iloc[-1]
    return _trade("opening_range", side, entry, out, live.index[0], "stop" if stopped.any() else "close")


def closing_trade(day: pd.DataFrame, prev_close: float) -> dict | None:
    t = day.index.strftime("%H:%M")
    if "09:55" not in t or "15:30" not in t:      # early close
        return None
    side = int(np.sign(day.Close[t == "09:55"].iloc[0] / prev_close - 1))
    last = day[t >= "15:30"]
    return _trade("last_half_hour", side, last.Open.iloc[0], last.Close.iloc[-1], last.index[0], "close") if side else None


def _trade(rule: str, side: int, entry: float, out: float, at: pd.Timestamp, reason: str) -> dict:
    return {"side": side, "entry": round(float(entry), 4), "exit": round(float(out), 4), "at": at.strftime("%H:%M"),
            "reason": reason, "ret": float(side * (out / entry - 1) - 2 * COST[rule])}


def score(bars: dict[str, pd.DataFrame], days: list[str]) -> dict[str, dict]:
    """{day: {rule: {"ret", "trades"}}} for each requested day that has enough history."""
    by_day = {s: {str(k): g for k, g in x.groupby(x.index.date)} for s, x in bars.items()}
    stocks = [s for s in bars if s not in ETFS]
    # Only true 9:30 bars, so a stock with a missing open can't be ranked on a later bar.
    vol = pd.DataFrame({s: {d: g.Volume.iloc[0] for d, g in by_day[s].items() if g.index[0].strftime("%H:%M") == "09:30"}
                        for s in stocks}).sort_index()
    usual = vol.rolling(VOL_DAYS, min_periods=VOL_DAYS).mean().shift(1)
    market = sorted(by_day["SPY"])
    out = {}
    for d in days:
        i = market.index(d)
        if d not in usual.index or usual.loc[d].notna().sum() < len(stocks) / 2 or i == 0:
            continue
        rel = (vol.loc[d] / usual.loc[d]).replace(np.inf, np.nan).dropna()
        rel = rel[[by_day[s][d].Open.iloc[0] >= MIN_PRICE for s in rel.index]].nlargest(PICKS)
        orb = [{"ticker": s, **t} for s in rel.index if (t := opening_trade(by_day[s][d]))]
        etf = [{"ticker": s, **t} for s in ETFS if d in by_day[s] and market[i - 1] in by_day[s]
               and (t := closing_trade(by_day[s][d], by_day[s][market[i - 1]].Close.iloc[-1]))]
        # A pick that never triggers leaves its share of the money in cash.
        out[d] = {"opening_range": {"ret": sum(t["ret"] for t in orb) / PICKS, "trades": orb},
                  "last_half_hour": {"ret": sum(t["ret"] for t in etf) / len(ETFS), "trades": etf}}
    return out


def record(book: dict[str, dict], rule: str, live: bool) -> dict:
    days = {d: v[rule] for d, v in book.items() if (d >= LIVE_FROM) == live}
    if not days:
        return {"days": 0, "trades": 0}
    r = pd.Series({d: v["ret"] for d, v in days.items()}).sort_index()
    tr = [t["ret"] for v in days.values() for t in v["trades"]]
    sd = r.std(ddof=1) if len(r) > 1 else 0
    return {"days": len(r), "trades": len(tr), "mean_day": float(r.mean()), "total": float((1 + r).prod() - 1),
            "worst_day": float(r.min()), "win_rate": float(np.mean([x > 0 for x in tr])) if tr else None,
            "t": float(r.mean() / (sd / np.sqrt(len(r)))) if sd > 0 else None}


def passed(replay: dict, live: dict) -> bool:
    return (live["days"] >= MIN_LIVE_DAYS and live["mean_day"] > 0 and (live["t"] or 0) >= MIN_T
            and replay["days"] > 0 and replay["mean_day"] > 0)


def export(book: dict[str, dict]) -> dict:
    from .agents import _clean
    rules = []
    for k, (name, how) in RULES.items():
        rep, live = record(book, k, False), record(book, k, True)
        rules.append({"key": k, "name": name, "how": how, "cost": COST[k], "replay": rep, "live": live, "passed": passed(rep, live)})
    out = {"generated": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M"), "live_from": LIVE_FROM, "min_live_days": MIN_LIVE_DAYS,
           "min_t": MIN_T, "rules": rules, "days": [{"date": d, **book[d]} for d in sorted(book, reverse=True)[:5]]}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(_clean(out), separators=(",", ":"), allow_nan=False), encoding="utf-8")
    return out


def run_daily() -> dict:
    from .agents import load_state, save_state
    state = load_state()
    book = state.setdefault("intraday", {})
    now = pd.Timestamp.now(tz="America/New_York")
    bars = fetch(ETFS + list(watchlist.sp500().symbol))
    done = [d for d in sorted({str(x) for x in bars["SPY"].index.date}) if d < str(now.date()) or now.hour * 60 + now.minute >= 965]
    book.update(score(bars, [d for d in done if d not in book]))    # a scored day is never rescored
    save_state(state)
    out = export(book)
    return {r["key"]: {"replay": r["replay"], "live": r["live"]} for r in out["rules"]}


if __name__ == "__main__":
    print(json.dumps(run_daily(), indent=1))
