"""Does SELLING options on S&P 500 stocks pay? Backtest only; nothing here is traded.

    python -m congress.options_sell       # rewrite data/options_sell_backtest.json

Structures (about 45 days to expiry, short strike 0.5 standard deviations out):
  cash_put     sell a put, holding the strike in cash
  put_spread   the same put, plus a bought put 1.3 SD out to cap the loss
  call_spread  the mirror image with calls
Closed at half the credit kept, at a loss of twice the credit, or after HOLD days.

Pass rule, fixed before the first run (10 tests, so MIN_T is 2.8):
  * mean P&L after costs > 0 in both halves, and
  * it beats holding the same exposure in shares, t >= MIN_T (a short put gains
    when stocks rise, so profit alone could just be the bull market), and
  * mean P&L stays > 0 if options were priced 5% lower than measured, because
    the price level is an assumption and is the seller's whole income.

P&L is a share of the money tied up: the strike for cash_put, the maximum loss
for spreads. Biases are those of options_model, and here they flatter: stocks
that collapsed out of the index are missing. Early assignment is ignored.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from . import options_model as om
from . import prices, watchlist
from .config import ROOT

REPORT = ROOT / "data" / "options_sell_backtest.json"
MIN_T = 2.8
NEAR, FAR = 0.5, 1.3
# Medians over 65 liquid names, live quotes of 2026-12-30: implied / model
# volatility, and slippage (a quarter of the bid-ask width) as a share of mid.
MARKUP = {("Put", NEAR): 1.11, ("Put", FAR): 1.17, ("Call", NEAR): 1.02, ("Call", FAR): 0.99}
SLIP = {("Put", NEAR): 0.02, ("Put", FAR): 0.075, ("Call", NEAR): 0.03, ("Call", FAR): 0.07}
TAKE, STOP = 0.5, -2.0     # of the credit
STRUCTURES = {"cash_put": ("Put", False), "put_spread": ("Put", True), "call_spread": ("Call", True)}
TESTS = [(s, k) for s in ("cash_put", "put_spread") for k in ("any", "trend_call", "pullback_call", "breakout_call")]
TESTS += [("call_spread", "any"), ("call_spread", "breakdown_put")]


def replay(spot: np.ndarray, vol: np.ndarray, structure: str, level: float = 1.0) -> dict[str, np.ndarray]:
    """P&L on capital for closes and model vols (without markup) of shape (trades, HOLD+1)."""
    kind, spread = STRUCTURES[structure]
    sign = 1 if kind == "Call" else -1
    years = (om.TARGET_DAYS - np.arange(om.HOLD + 1) * 7 / 5) / 365
    sd = vol[:, :1] * MARKUP[(kind, NEAR)] * np.sqrt(years[0])

    def leg(z):
        k = spot[:, :1] * np.exp(sign * z * sd)
        iv = vol * MARKUP[(kind, z)] * level
        v = om.bs(spot, k, years, iv, kind)
        h = 0.01 * spot[:, 0]     # exposure, by a 1% bump
        d = (om.bs(spot[:, 0] + h, k[:, 0], years[0], iv[:, 0], kind) - v[:, 0]) / h
        return k[:, 0], v, d, SLIP[(kind, z)] * v

    k1, short, d1, cost1 = leg(NEAR)
    owed, slip, d, capital = short, cost1, -d1, k1
    if spread:
        k2, long, d2, cost2 = leg(FAR)
        owed, slip, d = short - long, cost1 + cost2, d2 - d1
    credit = owed[:, 0] - slip[:, 0]
    if spread:
        capital = np.abs(k1 - k2) - credit
    pnl = credit[:, None] - owed - slip
    if spread:                    # closing can't cost more than the width
        pnl = np.maximum(pnl, -capital[:, None])
    hit = (pnl >= TAKE * credit[:, None]) | (pnl <= STOP * credit[:, None])
    hit[:, 0], hit[:, -1] = False, True
    out, i = hit.argmax(axis=1), np.arange(len(spot))
    good = credit > 0.01 * short[:, 0]
    return {"pnl": np.where(good, pnl[i, out] / capital, np.nan), "shares": d * (spot[i, out] - spot[:, 0]) / capital,
            "days": out, "credit": credit / capital}


def passes(r: dict) -> bool:
    return (r["mean_first"] > 0 and r["mean_second"] > 0 and r["over_shares"] > 0
            and r["t_over_shares"] >= MIN_T and r["mean_if_5pct_cheaper"] > 0)


def backtest(px: pd.DataFrame, added: pd.Series) -> dict:
    px = px.ffill(limit=3)
    member = px.notna() & (px.index.to_numpy()[:, None] >= pd.to_datetime(added.reindex(px.columns)).to_numpy()[None, :])
    sig = {k: v.to_numpy() for k, v in om.signals(px, member).items()}
    P, V, M, cal = px.to_numpy(), om.realized_vol(px).to_numpy(), member.to_numpy(), px.index
    days = np.arange(260, len(cal) - om.HOLD - 2, 5)
    results = {}
    for s in STRUCTURES:
        rows = []
        for d in days:
            e = d + 1
            S, W = P[e:e + om.HOLD + 1].T, V[e:e + om.HOLD + 1].T
            ok = np.flatnonzero(M[d] & np.isfinite(S).all(axis=1) & np.isfinite(W).all(axis=1) & (W > 0.05).all(axis=1))
            f = pd.DataFrame({"date": cal[e], **replay(S[ok], W[ok], s), "low": replay(S[ok], W[ok], s, 0.95)["pnl"], "any": True})
            for k, v in sig.items():
                f[k] = v[d][ok]
            rows.append(f)
        f = pd.concat(rows, ignore_index=True).dropna(subset=["pnl", "low"])
        f["month"] = f.date.dt.to_period("M")
        for name in [k for t, k in TESTS if t == s]:
            g = f[f[name]]
            r = {"n": len(g), "mean_pnl": g.pnl.mean(), "win_rate": (g.pnl > 0).mean(), "credit": g.credit.mean(),
                 "avg_days": g.days.mean(), "mean_first": g.pnl[g.date < om.SPLIT].mean(),
                 "mean_second": g.pnl[g.date >= om.SPLIT].mean(), "shares": g.shares.mean(),
                 "over_shares": (g.pnl - g.shares).mean(), "t_over_shares": om._t(g.pnl - g.shares, g.month),
                 "mean_if_5pct_cheaper": g.low.mean(), "worst_1pct": g.pnl.quantile(0.01),
                 "worst_month": g.groupby("month").pnl.mean().min()}
            r = {k: float(v) for k, v in r.items()}
            results[f"{s}:{name}"] = {**r, "passed": passes(r)}
    return {"run": pd.Timestamp.now().strftime("%Y-%m-%d"), "from": str(cal[days[0]].date()), "to": str(cal[-1].date()),
            "min_t": MIN_T, "results": results}


def main() -> None:
    uni = watchlist.sp500().set_index("symbol")
    px = prices.load_prices()
    out = backtest(px[[s for s in uni.index if s in px.columns]], uni.added)
    REPORT.write_text(json.dumps(out, indent=1))
    print(pd.DataFrame(out["results"]).T.to_string(float_format=lambda v: f"{v:.4f}"))


if __name__ == "__main__":
    main()
