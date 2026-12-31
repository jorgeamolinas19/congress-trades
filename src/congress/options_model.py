"""Option setups, a pricing model, and the backtest that gates them.

    python -m congress.options_model      # rerun the backtest, rewrite data/options_backtest.json

No free source has historical option prices, so the backtest prices options
with Black-Scholes at an implied volatility ESTIMATED from the stock's own past
moves (`model_iv`). That makes the absolute P&L approximate. The comparison
that matters is against `baseline`: the same structure bought on every S&P 500
stock in the same week, priced the same way. A setup has to beat that and make
money by itself.

The pass rule was fixed before the first run and must not be tuned to results:
  * mean P&L after costs > 0 in both halves (before / from SPLIT), and
  * excess over the baseline with t >= MIN_T (monthly means, autocorrelation-
    robust). 4 setups x 2 structures = 8 tests, so MIN_T is 2.7, not 2.

Known biases: only stocks still in the index are covered, each from the date it
joined (companies that later failed are missing, which flatters calls and hurts
puts); earnings dates aren't known historically, so windows include earnings
that the live screen avoids.

The report is committed and only changes when this is run by hand: re-testing a
gate every day on new data would eventually pass something by luck.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
from scipy.special import ndtr

from . import analysis, prices, watchlist
from .config import ROOT

REPORT = ROOT / "data" / "options_backtest.json"
RATE = 0.04
IV_MARKUP = 1.12         # implied / model volatility: median of 69 live at-the-money options, 2026-12-30
TARGET_DAYS = 45          # calendar days to expiry at entry
HOLD = 20                 # trading days
TAKE, STOP = 0.60, -0.50  # exit when the P&L is this share of the debit
SLIP = 0.025              # each way, as a share of the option's mid price
SPREAD_SD = 0.8           # short strike, in standard deviations to expiry
SPLIT = pd.Timestamp("2020-01-01")
MIN_T = 2.7

SETUPS = {
    "trend_call": {"kind": "Call", "label": "Uptrend near highs",
                   "why": "Above rising 50- and 200-day averages, top fifth of the index over 6 months, within 5% of its 1-year high."},
    "pullback_call": {"kind": "Call", "label": "Pullback in an uptrend",
                      "why": "Long-term uptrend, but it just fell unusually hard over 5 days."},
    "breakout_call": {"kind": "Call", "label": "Quiet stock breaking out",
                      "why": "Recent moves are among its calmest of the year and it just closed at a 20-day high in an uptrend."},
    "breakdown_put": {"kind": "Put", "label": "Downtrend breaking lower",
                      "why": "Below falling 50- and 200-day averages, bottom fifth of the index over 6 months, at a 20-day low."},
}
STRUCTURES = ("long", "spread")


# ---- pricing -----------------------------------------------------------------------
def bs(spot, strike, years, vol, kind, rate=RATE):
    """Black-Scholes value (no dividends); intrinsic value at expiry."""
    spot, strike, years, vol = (np.asarray(x, dtype=float) for x in (spot, strike, years, vol))
    sd = np.maximum(vol * np.sqrt(np.maximum(years, 0)), 1e-9)
    d1 = (np.log(spot / strike) + rate * years) / sd + sd / 2
    df = np.exp(-rate * years)
    if kind == "Call":
        return spot * ndtr(d1) - strike * df * ndtr(d1 - sd)
    return strike * df * ndtr(sd - d1) - spot * ndtr(-d1)


def delta(spot, strike, years, vol, kind, rate=RATE) -> float:
    sd = max(vol * np.sqrt(max(years, 0)), 1e-9)
    d = float(ndtr((np.log(spot / strike) + rate * years) / sd + sd / 2))
    return d if kind == "Call" else d - 1


def implied_vol(price, spot, strike, years, kind) -> float | None:
    """Volatility that reproduces `price`, by bisection; None if no volatility does."""
    lo, hi = 0.01, 5.0
    if not (years > 0 and bs(spot, strike, years, lo, kind) < price < bs(spot, strike, years, hi, kind)):
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if bs(spot, strike, years, mid, kind) < price else (lo, mid)
    return (lo + hi) / 2


def realized_vol(px: pd.DataFrame) -> pd.DataFrame:
    """Annualised volatility: recent (20-day) and usual (1-year) variance in equal parts."""
    r = np.log(px).diff()
    return np.sqrt((r.rolling(20).var() + r.rolling(252, min_periods=200).var()) / 2 * 252)


# ---- setups ------------------------------------------------------------------------
def signals(px: pd.DataFrame, member: pd.DataFrame | None = None) -> dict[str, pd.DataFrame]:
    """setup -> True where it fires, using closes up to and including that day."""
    px = px.ffill(limit=3)
    if member is None:
        member = px.notna()
    r = np.log(px).diff()
    ma50, ma200 = px.rolling(50).mean(), px.rolling(200).mean()
    rank = (px / px.shift(126) - 1).where(member).rank(axis=1, pct=True)
    vol20 = r.rolling(20).std()
    z5 = np.log(px / px.shift(5)) / (vol20.shift(5) * np.sqrt(5))
    up, down = (px > ma200) & (ma50 > ma200), (px < ma50) & (ma50 < ma200)
    out = {
        "trend_call": up & (px > ma50) & (rank >= 0.8) & (px >= 0.95 * px.rolling(252).max()),
        "pullback_call": up & (rank >= 0.6) & (z5 <= -1.5),
        "breakout_call": up & (px >= px.rolling(20).max()) & (vol20 <= vol20.rolling(252).quantile(0.2)),
        "breakdown_put": down & (rank <= 0.2) & (px <= px.rolling(20).min()),
    }
    return {k: v & member for k, v in out.items()}


# ---- backtest ----------------------------------------------------------------------
def replay(spot: np.ndarray, vol: np.ndarray, kind: str, structure: str) -> dict[str, np.ndarray]:
    """P&L (share of the debit) of trades given closes and model vols for the
    entry day and each of the next HOLD days: arrays of shape (trades, HOLD+1)."""
    sign = 1 if kind == "Call" else -1
    years = (TARGET_DAYS - np.arange(HOLD + 1) * 7 / 5) / 365
    k1 = spot[:, :1]
    value = bs(spot, k1, years, vol, kind)
    gross = value.copy()     # slippage is paid on every leg, so it scales with both premiums
    if structure == "spread":
        k2 = k1 * np.exp(sign * SPREAD_SD * vol[:, :1] * np.sqrt(years[0]))
        short = bs(spot, k2, years, vol, kind)
        value, gross = value - short, gross + short
    cost = value[:, :1] + SLIP * gross[:, :1]
    pnl = (value - SLIP * gross) / cost - 1
    hit = (pnl >= TAKE) | (pnl <= STOP)
    hit[:, 0] = False
    hit[:, -1] = True
    out = hit.argmax(axis=1)
    i = np.arange(len(spot))
    entry_delta = np.vectorize(delta)(spot[:, 0], k1[:, 0], years[0], vol[:, 0], kind)
    if structure == "spread":
        entry_delta = entry_delta - np.vectorize(delta)(spot[:, 0], k2[:, 0], years[0], vol[:, 0], kind)
    return {"pnl": pnl[i, out], "shares": entry_delta * (spot[i, out] - spot[:, 0]) / cost[:, 0], "days": out}


def _t(x: pd.Series, month: pd.Series) -> float:
    mu, se = analysis.hac_mean(x.groupby(month).mean().dropna())
    return float(mu / se)


def passes(res: dict) -> bool:
    return res["mean_first"] > 0 and res["mean_second"] > 0 and res["excess"] > 0 and res["t_excess"] >= MIN_T


def backtest(px: pd.DataFrame, added: pd.Series) -> dict:
    """Test every setup x structure on weekly entry dates, entering at the close AFTER the signal."""
    px = px.ffill(limit=3)
    member = px.notna() & (px.index.to_numpy()[:, None] >= pd.to_datetime(added.reindex(px.columns)).to_numpy()[None, :])
    vol = realized_vol(px) * IV_MARKUP
    sig = signals(px, member)
    P, V, cal = px.to_numpy(), vol.to_numpy(), px.index
    days = np.arange(260, len(cal) - HOLD - 2, 5)
    results = {}
    for kind in ("Call", "Put"):
        for structure in STRUCTURES:
            rows = []
            for d in days:
                e = d + 1
                S, W = P[e:e + HOLD + 1].T, V[e:e + HOLD + 1].T
                ok = np.flatnonzero(member.to_numpy()[d] & np.isfinite(S).all(axis=1) & np.isfinite(W).all(axis=1) & (W > 0.05).all(axis=1))
                if not len(ok):
                    continue
                rep = replay(S[ok], W[ok], kind, structure)
                f = pd.DataFrame({"date": cal[e], **rep})
                f["base"] = f.pnl.mean()
                for name, s in SETUPS.items():
                    if s["kind"] == kind:
                        f[name] = sig[name].to_numpy()[d][ok]
                rows.append(f)
            f = pd.concat(rows, ignore_index=True)
            f["month"] = f.date.dt.to_period("M")
            for name, s in SETUPS.items():
                if s["kind"] != kind:
                    continue
                g = f[f[name]]
                res = {
                    "n": int(len(g)), "months": int(g.month.nunique()), "mean_pnl": float(g.pnl.mean()),
                    "win_rate": float((g.pnl > 0).mean()), "avg_days": float(g.days.mean()),
                    "mean_first": float(g.pnl[g.date < SPLIT].mean()), "mean_second": float(g.pnl[g.date >= SPLIT].mean()),
                    "baseline": float(g.base.mean()), "excess": float((g.pnl - g.base).mean()),
                    "t_pnl": _t(g.pnl, g.month), "t_excess": _t(g.pnl - g.base, g.month),
                    "same_exposure_shares": float(g.shares.mean()),
                }
                results[f"{name}:{structure}"] = {**res, "passed": passes(res)}
    return {
        "run": pd.Timestamp.now().strftime("%Y-%m-%d"), "from": str(cal[days[0]].date()), "to": str(cal[-1].date()),
        "stocks": int(px.shape[1]), "split": str(SPLIT.date()), "min_t": MIN_T,
        "assumptions": {"iv_markup": IV_MARKUP, "slippage": SLIP, "days_to_expiry": TARGET_DAYS, "hold_days": HOLD, "take": TAKE, "stop": STOP},
        "results": results,
    }


def load_report() -> dict:
    return json.loads(REPORT.read_text()) if REPORT.exists() else {"results": {}}


def main() -> None:
    uni = watchlist.sp500().set_index("symbol")
    px = prices.load_prices()
    px = px[[s for s in uni.index if s in px.columns]]
    out = backtest(px, uni.added)
    REPORT.write_text(json.dumps(out, indent=1))
    print(f"{out['from']} -> {out['to']}, {out['stocks']} stocks")
    print(pd.DataFrame(out["results"]).T.to_string(float_format=lambda v: f"{v:.3f}"))


if __name__ == "__main__":
    main()
