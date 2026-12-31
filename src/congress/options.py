"""Options desk: screen the S&P 500 daily, paper-trade every idea, track the edge.

    python -m congress.options            # run today's step (free: no LLM calls)

Each run:
  1. Marks open paper trades to live quotes; closes them on target, stop or time.
  2. Fills yesterday's ideas. An idea fills on the first quotes dated AFTER the
     close it was based on, so it never trades at a price it was chosen from.
  3. Screens for new setups (congress.options_model), pulls their option chains,
     drops illiquid ones and picks a structure by rule: a long option when its
     implied volatility is no higher than usual for how the stock moves, a debit
     spread when it is expensive.
  4. Saves at-the-money implied volatility, building the history that a true
     IV rank needs (no free source sells it).

Only structures whose loss is limited to what you pay. An idea is labelled
"trade" only if its setup passed the backtest AND its paper record holds up
(`paper_ok`); otherwise "paper". State lives in the agent desk's state file.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from itertools import chain, zip_longest

import numpy as np
import pandas as pd

from . import options_model as om
from . import prices, watchlist
from .config import ROOT
from .recs import itm_chance

OUT = ROOT / "web" / "public" / "picks" / "options.json"
MAX_CHAINS = 70            # screened stocks whose chains are pulled per day
MAX_WIDTH = 0.15           # bid-ask width / mid of the at-the-money option
MIN_OI = 100
SLIP_OF_WIDTH = 0.25       # each fill is this share of the bid-ask width worse than mid
FEE = 0.0065               # per share and leg: $0.65 a contract
MIN_HOLD = 8               # trading days available before earnings, or the idea is skipped
STALE_DAYS = 5             # an idea that can't be filled within this many days is dropped
MIN_CLOSED, MIN_ENTRY_DAYS = 30, 10
IV_RANK_DAYS = 60
# One-week live test, rules fixed before its first fill. Trades ENTERED from start to end count and are
# followed until they close. Agent spending is raised until `spend_until` (UTC): ideas from the last
# day's close would fill after the test. agents.py applies the budget and the extra reviews.
TRIAL = {"start": "2026-12-31", "end": "2027-01-08", "spend_until": "2027-01-08 20:00", "cap_usd": 20.0,
         "reviews_per_day": 20, "min_trades": 10}
# Always snapshotted, so their implied-volatility history has no gaps.
CORE = ["AAPL", "ABBV", "ADBE", "AMD", "AMZN", "AVGO", "BA", "BAC", "C", "CAT", "COST", "CRM", "CSCO", "CVX", "DIS",
        "GE", "GOOGL", "GS", "HD", "INTC", "JNJ", "JPM", "KO", "LLY", "META", "MRK", "MSFT", "MU", "NFLX", "NKE",
        "NVDA", "ORCL", "PFE", "PLTR", "QCOM", "TSLA", "UBER", "UNH", "WMT", "XOM"]


def new_book() -> dict:
    return {"trades": [], "iv": {}, "last_scan": None, "funnel": {}}


# ---- quotes ------------------------------------------------------------------------
def _side(df: pd.DataFrame) -> list[dict]:
    d = df[["contractSymbol", "strike", "bid", "ask", "volume", "openInterest"]].fillna(0)
    return [{"contract": r.contractSymbol, "strike": float(r.strike), "bid": float(r.bid), "ask": float(r.ask),
             "volume": int(r.volume), "oi": int(r.openInterest)} for r in d.itertuples()]


def fetch(symbol: str, expiry: str | None = None, earnings: bool = False) -> dict | None:
    """One expiry's chain (the one nearest TARGET_DAYS unless given), or None if unavailable."""
    import yfinance as yf
    try:
        tk = yf.Ticker(symbol)
        today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
        if expiry is None:
            days = {e: (pd.Timestamp(e) - today).days for e in tk.options}
            days = {e: n for e, n in days.items() if 30 <= n <= 65}
            if not days:
                return None
            expiry = min(days, key=lambda e: abs(days[e] - om.TARGET_DAYS))
        ch = tk.option_chain(expiry)
        last = pd.concat([ch.calls.lastTradeDate, ch.puts.lastTradeDate]).max()
        out = {"symbol": symbol, "expiry": expiry, "spot": float(ch.underlying["regularMarketPrice"]),
               "date": last.tz_convert("America/New_York").strftime("%Y-%m-%d"),
               "Call": _side(ch.calls), "Put": _side(ch.puts), "earnings": None}
        if earnings:
            ahead = [pd.Timestamp(e) for e in (tk.calendar or {}).get("Earnings Date") or [] if pd.Timestamp(e) >= today]
            out["earnings"] = min(ahead).strftime("%Y-%m-%d") if ahead else None
        return out
    except Exception:  # noqa: BLE001 - one bad symbol must not stop the desk
        return None


def fetch_many(jobs: list[tuple]) -> list[dict | None]:
    with ThreadPoolExecutor(4) as ex:
        return list(ex.map(lambda j: fetch(*j), jobs))


def _mid(q: dict) -> float:
    return (q["bid"] + q["ask"]) / 2


def _width(q: dict) -> float:
    return (q["ask"] - q["bid"]) / _mid(q) if _mid(q) > 0 else float("inf")


def _tradable(q: dict) -> bool:
    return q["bid"] > 0 and q["ask"] > q["bid"]


def _years(expiry: str, date: str) -> float:
    return max((pd.Timestamp(expiry) - pd.Timestamp(date)).days, 0) / 365


def atm(c: dict, kind: str) -> tuple[dict, float] | None:
    """The at-the-money option and its implied volatility."""
    qs = [q for q in c[kind] if _tradable(q)]
    if not qs:
        return None
    q = min(qs, key=lambda q: abs(q["strike"] - c["spot"]))
    if abs(q["strike"] / c["spot"] - 1) > 0.05:
        return None
    iv = om.implied_vol(_mid(q), c["spot"], q["strike"], _years(c["expiry"], c["date"]), kind)
    return (q, iv) if iv else None


# ---- turning a setup into a trade -----------------------------------------------------
def exit_due(date: str, earnings: str) -> tuple[str, int]:
    """Last day to hold (time limit, or the session before earnings) and how many sessions that allows."""
    fill = np.busday_offset(date, 1, roll="backward")
    out = min(np.busday_offset(fill, om.HOLD), np.busday_offset(earnings, -1, roll="forward"))
    return str(out), int(np.busday_count(fill, out))


def build_idea(symbol: str, setup: str, c: dict, model_vol: float, names: dict) -> tuple[dict | None, str]:
    """(idea, "") or (None, why it was dropped)."""
    kind = om.SETUPS[setup]["kind"]
    if not c["earnings"]:
        return None, "earnings date unknown"
    due, sessions = exit_due(c["date"], c["earnings"])
    if sessions < MIN_HOLD:
        return None, "earnings too soon"
    top = atm(c, kind)
    if top is None:
        return None, "no usable quotes"
    q, iv = top
    if _width(q) > MAX_WIDTH or q["oi"] < MIN_OI:
        return None, "illiquid options"
    T, spot = _years(c["expiry"], c["date"]), c["spot"]
    ratio = iv / model_vol
    legs, structure = [{"side": 1, **q}], "long"
    if ratio > om.IV_MARKUP:
        sign = 1 if kind == "Call" else -1
        goal = q["strike"] * np.exp(sign * om.SPREAD_SD * iv * np.sqrt(T))
        shorts = [x for x in c[kind] if _tradable(x) and sign * (x["strike"] - q["strike"]) > 0]
        short = min(shorts, key=lambda x: abs(x["strike"] - goal), default=None)
        if short is None or _width(short) > 2 * MAX_WIDTH:
            return None, "illiquid options"
        legs.append({"side": -1, **short})
        structure = "spread"
    cost = entry_cost(legs)
    if cost <= 0:
        return None, "no usable quotes"
    width = abs(legs[-1]["strike"] - q["strike"])
    if structure == "spread" and cost >= width:
        return None, "no upside after costs"
    breakeven = q["strike"] + (cost if kind == "Call" else -cost)
    vols = [x["volume"] for x in c[kind]]
    return {
        "id": f"{symbol}:{setup}:{c['date']}", "ticker": symbol, "name": names.get(symbol), "setup": setup, "kind": kind,
        "structure": structure, "key": f"{setup}:{structure}", "expiry": c["expiry"],
        "legs": [{k: leg[k] for k in ("side", "contract", "strike", "bid", "ask", "oi")} for leg in legs],
        "idea_date": c["date"], "spot": spot, "earnings": c["earnings"], "exit_due": due, "status": "pending",
        "cost": cost, "max_loss_usd": cost * 100, "max_gain_usd": (width - cost) * 100 if structure == "spread" else None,
        "breakeven": breakeven, "breakeven_move": breakeven / spot - 1,
        "profit_chance": itm_chance(spot, breakeven, T * 365, iv, kind),
        "iv": iv, "iv_ratio": ratio, "flow": sum(vols) / max(1, sum(x["oi"] for x in c[kind])), "agent": None,
    }, ""


def entry_cost(legs: list[dict]) -> float:
    """Debit per share: mid, plus slippage and fees on every leg."""
    return sum(x["side"] * _mid(x) + SLIP_OF_WIDTH * (x["ask"] - x["bid"]) + FEE for x in legs)


def exit_value(legs: list[dict]) -> float:
    """Proceeds per share after slippage and fees. The position can't be worth less than nothing."""
    return max(0.0, sum(x["side"] * _mid(x) - SLIP_OF_WIDTH * (x["ask"] - x["bid"]) - FEE for x in legs))


# ---- the paper ledger ------------------------------------------------------------------
def _quoted_legs(t: dict, c: dict | None) -> list[dict] | None:
    """The trade's legs at current quotes. A zero bid is a real price for a dying
    option; no bid and no ask means the market is shut or the contract is gone."""
    if c is None:
        return None
    book = {q["contract"]: q for q in c[t["kind"]]}
    legs = [{**x, **book[x["contract"]]} for x in t["legs"] if x["contract"] in book]
    return legs if len(legs) == len(t["legs"]) and all(x["ask"] > 0 and x["ask"] >= x["bid"] for x in legs) else None


def _close(t: dict, date: str, value: float, spot: float, reason: str) -> None:
    e = t["entry"]
    t["status"] = "closed"
    t["exit"] = {"date": date, "value": value, "spot": spot, "reason": reason, "pnl_pct": value / e["cost"] - 1,
                 "pnl_usd": (value - e["cost"]) * 100, "shares_pct": e["delta"] * (spot - e["spot"]) / e["cost"],
                 "days": int(np.busday_count(e["date"], date))}


def step_trade(t: dict, c: dict | None, today: str, closes: pd.DataFrame) -> None:
    """Advance one pending or open trade using chain `c` (None if quotes are unavailable)."""
    legs = _quoted_legs(t, c)
    if t["status"] == "pending":
        if legs and c["date"] > t["idea_date"]:
            cost = entry_cost(legs)
            T, iv = _years(t["expiry"], c["date"]), t["iv"]
            if cost > 0.01 and c["date"] < t["exit_due"]:
                d = sum(x["side"] * om.delta(c["spot"], x["strike"], T, iv, t["kind"]) for x in legs)
                t["status"] = "open"
                t["entry"] = {"date": c["date"], "cost": cost, "spot": c["spot"], "delta": d}
                value = exit_value(legs)
                t["mark"] = {"date": c["date"], "value": value, "spot": c["spot"], "pnl_pct": value / cost - 1}
                return
        if (pd.Timestamp(today) - pd.Timestamp(t["idea_date"])).days > STALE_DAYS:
            t["status"] = "dropped"
        return
    if legs and c["date"] > t["mark"]["date"]:
        value = exit_value(legs)
        pnl = value / t["entry"]["cost"] - 1
        t["mark"] = {"date": c["date"], "value": value, "spot": c["spot"], "pnl_pct": pnl}
        reason = "target" if pnl >= om.TAKE else "stop" if pnl <= om.STOP else "time" if c["date"] >= t["exit_due"] else None
        if reason:
            _close(t, c["date"], value, c["spot"], reason)
    elif today > t["expiry"]:
        # No quote ever came: settle at what the option was worth at expiry, never drop the loss.
        s = closes[t["ticker"]].dropna().loc[:t["expiry"]]
        spot, sign = float(s.iloc[-1]), 1 if t["kind"] == "Call" else -1
        value = max(0.0, sum(x["side"] * max(0.0, sign * (spot - x["strike"])) for x in t["legs"]))
        _close(t, t["expiry"], value, spot, "expired")


def record(trades: list[dict]) -> dict:
    """Edge of closed trades. Trades opened the same day move together, so the
    t-statistic counts entry days, not trades."""
    x = pd.DataFrame([{"day": t["entry"]["date"], "pnl": t["exit"]["pnl_pct"], "shares": t["exit"]["shares_pct"]}
                      for t in trades if t["status"] == "closed"])
    if x.empty:
        return {"n": 0, "days": 0}
    d = x.groupby("day").pnl.mean()
    sd = d.std(ddof=1) if len(d) > 1 else 0
    return {"n": len(x), "days": len(d), "mean_pnl": float(x.pnl.mean()), "win_rate": float((x.pnl > 0).mean()),
            "shares": float(x.shares.mean()), "t": float(d.mean() / (sd / np.sqrt(len(d)))) if sd > 0 else None}


def trial(trades: list[dict], today: str) -> dict:
    """The live test so far. Open trades count at what they would sell for now, after costs."""
    def group(ts):
        last = [(t["exit"] if t["status"] == "closed" else t["mark"], t["entry"]) for t in ts]
        return {"n": len(ts), "open": sum(t["status"] == "open" for t in ts), "days": len({e["date"] for _, e in last}),
                "mean_pnl": float(np.mean([x["pnl_pct"] for x, _ in last])) if ts else None,
                "shares": float(np.mean([e["delta"] * (x["spot"] - e["spot"]) / e["cost"] for x, e in last])) if ts else None}

    mine = [t for t in trades if t["status"] in ("open", "closed") and TRIAL["start"] <= t["entry"]["date"] <= TRIAL["end"]]
    agree = group([t for t in mine if t["agent"] and t["agent"]["agrees"]])
    other = group([t for t in mine if not (t["agent"] and t["agent"]["agrees"])])
    if agree["n"] < TRIAL["min_trades"] or not other["n"]:
        verdict = "too_few"
    else:
        rivals, x = (0, agree["shares"], other["mean_pnl"]), agree["mean_pnl"]
        verdict = "ahead" if x > max(rivals) else "behind" if x < min(rivals) else "mixed"
    stage = "running" if today <= TRIAL["end"] else "following" if agree["open"] + other["open"] else "final"
    return {**TRIAL, "stage": stage, "verdict": verdict, "all": group(mine), "agree": agree, "other": other}


def paper_ok(r: dict) -> bool:
    return r["n"] >= MIN_CLOSED and r["days"] >= MIN_ENTRY_DAYS and r["mean_pnl"] > 0


def label(key: str, trades: list[dict], report: dict) -> tuple[str, str]:
    """("trade" | "paper", why)."""
    b = report["results"].get(key)
    if not b or not b["passed"]:
        return "paper", "This setup did not pass the historical test."
    r = record([t for t in trades if t["key"] == key])
    if not paper_ok(r):
        return "paper", f"Passed the historical test; its paper record isn't there yet ({r['n']} of {MIN_CLOSED} closed trades)."
    return "trade", "Passed the historical test and is ahead on paper."


# ---- screening ---------------------------------------------------------------------------
def screen(px: pd.DataFrame, limit: int = MAX_CHAINS) -> list[tuple[str, str]]:
    """Today's (symbol, setup) pairs, taken evenly across setups, one setup per symbol."""
    last = {k: v.iloc[-1] for k, v in om.signals(px.iloc[-600:]).items()}
    strength = (px.iloc[-1] / px.iloc[-127] - 1).abs()
    queues = [[(s, k) for s in strength[v].sort_values(ascending=False).index] for k, v in last.items()]
    out, seen = [], set()
    for s, k in filter(None, chain.from_iterable(zip_longest(*queues))):
        if s not in seen:
            seen.add(s)
            out.append((s, k))
    return out[:limit]


def iv_rank(history: dict[str, float]) -> float | None:
    v = list(history.values())
    return sum(x <= v[-1] for x in v) / len(v) if len(v) >= IV_RANK_DAYS else None


def scan(book: dict, px: pd.DataFrame, names: dict, date: str) -> int:
    pairs = screen(px)
    busy = {(t["ticker"], t["setup"]) for t in book["trades"] if t["status"] in ("pending", "open")}
    fresh = [p for p in pairs if p not in busy]
    setup_of = dict(fresh)
    symbols = list(setup_of) + [s for s in CORE if s not in setup_of]
    chains = fetch_many([(s, None, s in setup_of) for s in symbols])
    model = om.realized_vol(px.iloc[-300:].ffill(limit=3)).iloc[-1]
    dropped: dict[str, int] = {}
    quoted = added = 0
    for s, c in zip(symbols, chains):
        a = atm(c, "Call") if c else None
        if a:
            quoted += 1
            h = book["iv"].setdefault(s, {})
            h[c["date"]] = round(a[1], 4)
            book["iv"][s] = dict(sorted(h.items())[-260:])
        if s not in setup_of:
            continue
        idea, why = build_idea(s, setup_of[s], c, float(model[s]), names) if c else (None, "no usable quotes")
        if idea is None:
            dropped[why] = dropped.get(why, 0) + 1
        elif not any(t["id"] == idea["id"] for t in book["trades"]):
            book["trades"].append({**idea, "iv_rank": iv_rank(book["iv"][s]) if a else None})
            added += 1
    book["funnel"] = {"date": date, "stocks": int(px.iloc[-1].notna().sum()), "setups": len(pairs),
                      "already_open": len(pairs) - len(fresh), "dropped": dropped, "ideas": added}
    if quoted >= len(symbols) / 2:      # otherwise the market data was down: scan again next run
        book["last_scan"] = date
    return added


# ---- agents -----------------------------------------------------------------------------
def _new_ideas(book: dict) -> list[dict]:
    """The latest ideas, best backtested setup first, then cheapest implied volatility."""
    res = om.load_report()["results"]
    ideas = [t for t in book["trades"] if t["status"] == "pending"]
    return sorted(ideas, key=lambda t: (-res.get(t["key"], {}).get("excess", -1), t["iv_ratio"]))


def describe(t: dict) -> str:
    a = t["legs"][0]
    if t["structure"] == "long":
        return f"Buy the {t['expiry']} ${a['strike']:g} {t['kind'].lower()}"
    return f"Buy the {t['expiry']} ${a['strike']:g} / sell the ${t['legs'][1]['strike']:g} {t['kind'].lower()}"


def agent_rows(book: dict) -> list[dict]:
    rows = []
    for t in _new_ideas(book):
        if t["agent"]:
            continue
        s, up = om.SETUPS[t["setup"]], t["kind"] == "Call"
        rows.append({
            "ticker": t["ticker"], "asset_name": t["name"], "member": "options desk", "source": "options", "option_id": t["id"],
            "context": f"--- Options desk question ---\nA screen flagged this stock: {s['label']}. {s['why']}\n"
                       f"The desk is considering a {'bullish' if up else 'bearish'} trade held at most until {t['exit_due']}: {describe(t)} "
                       f"for about ${t['cost'] * 100:,.0f} per contract. It needs the stock {'above' if up else 'below'} ${t['breakeven']:.2f} "
                       f"({t['breakeven_move']:+.1%}) at expiry to break even. Implied volatility is {t['iv']:.0%}, {t['iv_ratio']:.2f}x the stock's "
                       f"own recent volatility ({om.IV_MARKUP:.2f}x is typical). Next earnings: {t['earnings']}, after the planned exit.\n"
                       "Judge the stock's direction over that window only. Rate Buy/Overweight only if you expect a rise large and soon "
                       "enough to matter, Sell/Underweight only for such a fall, otherwise Hold."})
    return rows


def attach(book: dict, dec: dict) -> None:
    """Record an agent rating on today's ideas for that stock."""
    for t in book["trades"]:
        if t["ticker"] == dec["ticker"] and t["status"] == "pending" and not t["agent"] and not dec["error"]:
            t["agent"] = {"decision_id": dec["id"], "rating": dec["rating"], "date": dec["data_date"],
                          "agrees": dec["action"] == ("buy" if t["kind"] == "Call" else "sell")}


def lessons(book: dict, seen: set[str]) -> list[dict]:
    """Closed ideas the agents had rated, in the format of agents.build_lessons."""
    out = []
    for t in book["trades"]:
        if t["status"] != "closed" or not t["agent"] or t["id"] in seen:
            continue
        x = t["exit"]
        out.append({"id": t["id"], "ticker": t["ticker"], "sector": "", "pnl_pct": x["pnl_pct"], "created": x["date"],
                    "lesson": f"OPTION {describe(t)} ({om.SETUPS[t['setup']]['label']}), agents rated {t['agent']['rating']} → "
                              f"{x['pnl_pct']:+.0%} ({'WIN' if x['pnl_pct'] > 0 else 'LOSS'}, {x['days']}d) | Stock moved "
                              f"{x['spot'] / t['entry']['spot'] - 1:+.1%} | Exit: {x['reason']}"})
    return out


# ---- export and daily entry point ------------------------------------------------------------
def export(book: dict) -> dict:
    from .agents import _clean
    report, trades = om.load_report(), book["trades"]

    def view(t):
        lab, why = label(t["key"], trades, report)
        return {**t, "title": describe(t), "setup_label": om.SETUPS[t["setup"]]["label"], "why": om.SETUPS[t["setup"]]["why"],
                "label": lab, "label_why": why}

    closed = [t for t in trades if t["status"] == "closed"]
    keys = [f"{s}:{x}" for s in om.SETUPS for x in om.STRUCTURES]
    groups = {"agree": [t for t in closed if t["agent"] and t["agent"]["agrees"]],
              "disagree": [t for t in closed if t["agent"] and not t["agent"]["agrees"]],
              "unreviewed": [t for t in closed if not t["agent"]]}
    out = {
        "generated": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M"), "funnel": book["funnel"],
        "rules": {"hold": om.HOLD, "take": om.TAKE, "stop": om.STOP, "min_closed": MIN_CLOSED, "min_days": MIN_ENTRY_DAYS,
                  "iv_days": max((len(h) for h in book["iv"].values()), default=0), "iv_needed": IV_RANK_DAYS},
        "ideas": [view(t) for t in _new_ideas(book)],
        "open": [view(t) for t in trades if t["status"] == "open"],
        "closed": [view(t) for t in sorted(closed, key=lambda t: t["exit"]["date"], reverse=True)[:200]],
        "trial": trial(trades, pd.Timestamp.now(tz="America/New_York").strftime("%Y-%m-%d")),
        "record": record(closed), "by_agents": {k: record(v) for k, v in groups.items()},
        "setups": [{"key": k, "label": om.SETUPS[k.split(":")[0]]["label"], "kind": om.SETUPS[k.split(":")[0]]["kind"],
                    "structure": k.split(":")[1], "backtest": report["results"].get(k),
                    "paper": record([t for t in closed if t["key"] == k]), "label_now": label(k, trades, report)[0]} for k in keys],
        "backtest": {k: v for k, v in report.items() if k != "results"},
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(_clean(out), separators=(",", ":"), allow_nan=False), encoding="utf-8")
    return out


def run_daily() -> dict:
    from .agents import load_state, save_state
    state = load_state()
    book = state.setdefault("options", new_book())
    uni = watchlist.sp500().set_index("symbol")
    px = prices.load_prices()
    date = px.index.max().strftime("%Y-%m-%d")
    today = pd.Timestamp.now(tz="America/New_York").strftime("%Y-%m-%d")
    live = [t for t in book["trades"] if t["status"] in ("pending", "open")]
    jobs = sorted({(t["ticker"], t["expiry"]) for t in live})
    chains = dict(zip(jobs, fetch_many(jobs)))
    for t in live:
        step_trade(t, chains[(t["ticker"], t["expiry"])], today, px)
    if book["last_scan"] != date:
        scan(book, px[[s for s in uni.index if s in px.columns]], uni.name.to_dict(), date)
    save_state(state)
    export(book)
    status = pd.Series([t["status"] for t in book["trades"]], dtype=object).value_counts().to_dict()
    return {"funnel": book["funnel"], "trades": status}


if __name__ == "__main__":
    print(run_daily())
