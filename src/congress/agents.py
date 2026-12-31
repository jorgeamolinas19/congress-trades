"""The agent desk: TradingAgents' view of congressional buys and watchlist
stocks, tracked in $1,000 paper accounts next to SPY.

    python -m congress.agents analyze AAPL     # one real (paid) analysis, recorded
    python -m congress.agents status           # budget, decisions, accounts

How it fits together
  * `run_daily` (called by congress.daily) scores the day's new disclosed buys,
    picks the best candidates that the budget allows, runs TradingAgents on each,
    and records the five-tier rating (Buy / Overweight / Hold / Underweight /
    Sell) with the debate and risk write-ups.
  * Each analysis is enriched with live fundamentals, analyst consensus, news,
    and insider activity from Tauric (free tier, 10K credits/day) or yfinance.
  * A rating becomes a paper trade by the rules in congress.paper: Buy invests
    $150, Overweight $100, at the next close; Sell and Underweight close the
    position, Hold does nothing; positions are closed after 20 trading days.
  * The account is replayed from the decision list every time (never stored).
  * The result goes to web/public/picks/agents.json, which is git-ignored (it
    changes daily) and deployed straight to the public site.

Money
  Every LLM call is metered by `BudgetGuard` (tokens x list price x a 25%
  safety margin). A run aborts the moment it would cross its per-run ceiling,
  and no run starts unless the month's cap (default $15) still has room after the
  run's expected cost, paced evenly across the month.
"""
from __future__ import annotations

import calendar
import copy
import json
import math
import os
import re
import tempfile
import threading
import time
from collections import Counter
from itertools import chain, zip_longest
from pathlib import Path

import numpy as np
import pandas as pd

from . import options, paper, prices
from .config import PROCESSED, ROOT

# Load .env if present (no dependency required)
_env_path = ROOT / ".env"
if _env_path.exists():
    for _line in _env_path.read_text().splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _, _v = _line.partition("=")
            os.environ.setdefault(_k.strip(), _v.strip().strip("\"'"))

PRIVATE = ROOT / "data" / "private"
STATE_PATH = Path(os.environ.get("AGENTS_STATE_PATH") or PRIVATE / "agents_state.json")
OUT = Path(os.environ.get("AGENTS_OUT_PATH") or ROOT / "web" / "public" / "picks" / "agents.json")
RULES = paper.Rules()

# ---- money ---------------------------------------------------------------------
MONTHLY_CAP_USD = min(15.0, float(os.environ.get("AGENTS_MONTHLY_CAP_USD", "15.0")))
HARD_STOP = 0.95          # never plan to spend past 95% of the cap
SAFETY = 1.25             # list prices can drift; pad every estimate
MAX_RUN_USD = 0.60        # a single analysis is aborted past this
DEFAULT_RUN_ESTIMATE = 0.35
SLOTS = {"congress": 3, "options": 2, "watchlist": 1}   # analyses per market day, so no source starves the others
UNTRACKED_CALL_USD = 0.01  # an LLM call that reports no token usage is charged this flat amount
# USD per 1M tokens (input, output). Models not listed are billed at the
# expensive UNKNOWN_PRICE so a surprise model can only overstate spend.
PRICES = {
    "gpt-5-nano": (0.05, 0.40), "gpt-5-mini": (0.25, 2.00), "gpt-5": (1.25, 10.00),
    "gpt-4.1-nano": (0.10, 0.40), "gpt-4.1-mini": (0.40, 1.60), "gpt-4.1": (2.00, 8.00),
    "gpt-4o-mini": (0.15, 0.60), "gpt-4o": (2.50, 10.00),
}
UNKNOWN_PRICE = (10.0, 40.0)

MODELS = {"quick": os.environ.get("AGENTS_QUICK_MODEL", "gpt-4.1-mini"),
          "deep": os.environ.get("AGENTS_DEEP_MODEL", "gpt-4.1")}
# Settings that bound how much each analysis reads and says.
TA_LIMITS = {"max_debate_rounds": 1, "max_risk_discuss_rounds": 1, "max_tool_rounds": 8,
             "news_article_limit": 10, "global_news_article_limit": 5, "global_news_lookback_days": 5,
             "openai_reasoning_effort": "low", "checkpoint_enabled": False}

QUOTA_MARKERS = ("insufficient_quota", "credit_balance_exhausted", "no credits remaining", "billing_hard_limit")
MAX_CONSECUTIVE_FAILURES = 2
COOLDOWN_DAYS = 10         # don't re-analyze a ticker sooner than this (skipped if position already closed)

# ponytail: tiered sizing — Buy gets 1.5x, Overweight 1x, default fallback 1x
POSITION_TIERS = {"Buy": 150.0, "Overweight": 100.0}
CLIP = 5000                # characters kept per report section
MAX_LESSONS = 50           # keep only the most recent lessons in state


def price_usd(model: str, tokens_in: int, tokens_out: int) -> float:
    key = max((k for k in PRICES if (model or "").startswith(k)), key=len, default=None)
    pin, pout = PRICES[key] if key else UNKNOWN_PRICE
    return (tokens_in * pin + tokens_out * pout) / 1e6


class BudgetExceeded(RuntimeError):
    pass


try:  # langchain is only needed when a real analysis runs
    from langchain_core.callbacks import BaseCallbackHandler as _Base
except ImportError:  # pragma: no cover
    _Base = object


class BudgetGuard(_Base):
    """Meters every LLM call; aborts the run when its estimated cost passes `max_usd`."""

    raise_error = True   # let BudgetExceeded stop the graph instead of being logged and swallowed

    def __init__(self, max_usd: float, fallback_model: str = ""):
        self.max_usd = max_usd
        self.fallback_model = fallback_model
        self.by_model: dict[str, dict] = {}
        self.untracked = 0
        self._lock = threading.Lock()

    @property
    def usd(self) -> float:
        raw = sum(price_usd(m, v["in"], v["out"]) for m, v in self.by_model.items())
        return (raw + self.untracked * UNTRACKED_CALL_USD) * SAFETY

    @property
    def tokens(self) -> tuple[int, int]:
        return (sum(v["in"] for v in self.by_model.values()), sum(v["out"] for v in self.by_model.values()))

    def record(self, model: str | None, tokens_in: int | None, tokens_out: int | None) -> None:
        with self._lock:
            if tokens_in is None and tokens_out is None:
                self.untracked += 1
            else:
                m = self.by_model.setdefault(model or self.fallback_model or "unknown", {"in": 0, "out": 0, "calls": 0})
                m["in"] += int(tokens_in or 0)
                m["out"] += int(tokens_out or 0)
                m["calls"] += 1
            over = self.usd > self.max_usd
        if over:
            raise BudgetExceeded(f"run cost passed its ${self.max_usd:.2f} ceiling (about ${self.usd:.2f})")

    def on_llm_end(self, response, **kwargs):  # langchain callback
        for gens in getattr(response, "generations", []) or []:
            for g in gens:
                msg = getattr(g, "message", None)
                um = getattr(msg, "usage_metadata", None) or {}
                meta = getattr(msg, "response_metadata", None) or {}
                model = meta.get("model_name") or meta.get("model") or (getattr(response, "llm_output", None) or {}).get("model_name")
                if um:
                    self.record(model, um.get("input_tokens"), um.get("output_tokens"))
                else:
                    self.record(model, None, None)


# ---- state -----------------------------------------------------------------------
def new_state() -> dict:
    return {"version": 1, "created": pd.Timestamp.now().strftime("%Y-%m-%d"), "decisions": [],
            "stats_picks": [], "ledger": {}, "errors": [], "lessons": []}


def load_state(path: Path = STATE_PATH) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return new_state()


def save_state(state: dict, path: Path = STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, separators=(",", ":"), default=float), encoding="utf-8")
    tmp.replace(path)   # atomic: a crash can't leave half a file


def month_key(now: pd.Timestamp) -> str:
    return pd.Timestamp(now).strftime("%Y-%m")


def month_spent(state: dict, now: pd.Timestamp) -> float:
    return float(state["ledger"].get(month_key(now), {}).get("usd", 0.0))


def estimate_run_cost(state: dict) -> float:
    recent = [d["cost_usd"] for d in state["decisions"][-6:] if d.get("cost_usd")]
    return min(MAX_RUN_USD, max(recent) * 1.2) if recent else DEFAULT_RUN_ESTIMATE


def in_trial(now: pd.Timestamp) -> bool:
    return pd.Timestamp(options.TRIAL["start"]) <= now < pd.Timestamp(options.TRIAL["spend_until"])


def budget_left(state: dict, now: pd.Timestamp) -> float:
    if in_trial(now):
        return options.TRIAL["cap_usd"] - state.get("trial_usd", 0.0)
    return MONTHLY_CAP_USD * HARD_STOP - month_spent(state, now)


def can_run(state: dict, now: pd.Timestamp, est: float, cap: float = MONTHLY_CAP_USD) -> tuple[bool, str]:
    """Whether another analysis fits: inside the hard stop, and not ahead of an
    even spend across the month (one run is always allowed if the budget has room).
    The options trial has its own total and no pacing; its spend still lands in the month's ledger."""
    if in_trial(now):
        left = budget_left(state, now)
        return (True, "") if est <= left else (False, f"trial budget: ${left:.2f} left of ${options.TRIAL['cap_usd']:.2f}")
    spent = month_spent(state, now)
    if spent + est > cap * HARD_STOP:
        return False, f"monthly budget: ${spent:.2f} spent of ${cap:.2f}, next run needs about ${est:.2f}"
    days = calendar.monthrange(now.year, now.month)[1]
    pace = cap * HARD_STOP * pd.Timestamp(now).day / days
    if spent + est > max(pace, est):
        return False, f"pacing: ${spent:.2f} spent, ${pace:.2f} allowed by day {pd.Timestamp(now).day} of {days}"
    return True, ""


def add_to_ledger(state: dict, now: pd.Timestamp, usd: float, tokens_in: int, tokens_out: int, runs: int = 1) -> None:
    m = state["ledger"].setdefault(month_key(now), {"usd": 0.0, "runs": 0, "tokens_in": 0, "tokens_out": 0})
    m["usd"] = round(m["usd"] + usd, 6)
    if in_trial(now):
        state["trial_usd"] = round(state.get("trial_usd", 0.0) + usd, 6)
    m["runs"] += runs
    m["tokens_in"] += int(tokens_in)
    m["tokens_out"] += int(tokens_out)


# ---- choosing what to analyze ------------------------------------------------------
def _slug(name) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")


def register_stats_picks(state: dict, rows: list[dict], data_date) -> int:
    """Remember the first day each statistical-model pick (Buy/Watch) appeared,
    so that account can be replayed later from what was known on that day."""
    have = {p["id"] for p in state["stats_picks"]}
    added = 0
    for r in rows:
        if r.get("side") == "buy" and r.get("asset_class") == "Stock" and r.get("rec") in ("buy", "watch") and r.get("ticker"):
            pid = f"{r['ticker']}|{r['member_id']}|{r['filing_date']}"
            if pid not in have:
                state["stats_picks"].append({"id": pid, "ticker": r["ticker"], "symbol": prices.yf_symbol(r["ticker"]),
                                             "member": r["member"], "data_date": pd.Timestamp(data_date).strftime("%Y-%m-%d"),
                                             "score": r.get("score") or 0.0, "action": "buy"})
                have.add(pid)
                added += 1
    return added


def _cooldown_tickers(state: dict, data_date, closed_ids: set[str]) -> set[str]:
    """Tickers that were analyzed recently and whose position is still open (or held)."""
    cutoff = pd.Timestamp(data_date) - pd.Timedelta(days=COOLDOWN_DAYS)
    out = set()
    for d in state["decisions"]:
        if pd.Timestamp(d["data_date"]) > cutoff:
            # ponytail: skip cooldown if position already closed — new info deserves a fresh look
            if d["id"] not in closed_ids:
                out.add(d["ticker"])
    return out


def select_candidates(rows: list[dict], state: dict, data_date, held: set[str],
                      closed_ids: set[str] | None = None, limit: int = SLOTS["congress"]) -> list[dict]:
    """New disclosed stock buys, best statistical score first, one per ticker.
    Late filings and takeover headlines are skipped: the stats model already
    rules them out and they aren't worth the budget."""
    recent = _cooldown_tickers(state, data_date, closed_ids or set())
    best: dict[str, dict] = {}
    for r in rows:
        if r.get("side") != "buy" or r.get("asset_class") != "Stock" or not r.get("ticker") or r.get("score") is None:
            continue
        first = (r.get("reasons") or [""])[0]
        if first.startswith("Recent takeover"):
            continue
        if r["ticker"] in recent:
            continue
        if r["ticker"] not in best or r["score"] > best[r["ticker"]]["score"]:
            best[r["ticker"]] = r
    ranked = sorted(best.values(), key=lambda r: (prices.yf_symbol(r["ticker"]) in held, -r["score"]))
    return ranked[:limit]


def select_watchlist_candidates(state: dict, data_date, held: set[str],
                                closed_ids: set[str] | None = None, limit: int = SLOTS["watchlist"]) -> list[dict]:
    """Watchlist stocks due for analysis. Same cooldown rules as congressional picks."""
    from . import watchlist
    entries = watchlist.load()
    if not entries:
        return []
    recent = _cooldown_tickers(state, data_date, closed_ids or set())
    rows = watchlist.as_rows(entries)
    out = [r for r in rows if r["ticker"] not in recent and prices.yf_symbol(r["ticker"]) not in held]
    return out[:limit]


def plan_runs(by_source: dict[str, list[dict]], state: dict, data_date, slots: dict[str, int] = SLOTS) -> list[dict]:
    """Today's analyses: each source up to its slots, taken in turn so that a
    budget stop cuts every source evenly. Slots already used for this market day
    count, so a second run the same day spends nothing extra."""
    date = pd.Timestamp(data_date).strftime("%Y-%m-%d")
    used = Counter(d.get("source", "congress") for d in state["decisions"] if d["data_date"] == date)
    queues = [by_source.get(s, [])[:max(0, n - used[s])] for s, n in slots.items()]
    out, seen = [], set()
    for r in filter(None, chain.from_iterable(zip_longest(*queues))):
        if r["ticker"] not in seen:
            seen.add(r["ticker"])
            out.append(r)
    return out


# ---- feedback loop: outcome-based lessons for agents --------------------------------
def build_lessons(state: dict, closed: list[dict]) -> list[dict]:
    """Match closed positions to their original decisions and generate lessons.
    Each lesson is a compact string the agents can learn from on future analyses."""
    decisions_by_id = {d["id"]: d for d in state["decisions"]}
    seen = {l["id"] for l in state.get("lessons", [])}
    new = []
    for c in closed:
        did = c["decision_id"]
        if did in seen or did not in decisions_by_id:
            continue
        d = decisions_by_id[did]
        pnl = c["pnl_pct"] * 100
        outcome = f"+{pnl:.1f}%" if pnl >= 0 else f"{pnl:.1f}%"
        win = "WIN" if pnl > 0 else "LOSS"
        bull = (d.get("sections", {}).get("bull") or "")[:200].replace("\n", " ").strip()
        bear = (d.get("sections", {}).get("bear") or "")[:200].replace("\n", " ").strip()
        parts = [f"{d['ticker']} rated {d['rating']} → {outcome} ({win}, {c['days_held']}d)"]
        if bull:
            parts.append(f"Bull thesis: {bull}")
        if bear:
            parts.append(f"Bear thesis: {bear}")
        reason = c.get("reason", "time")
        parts.append(f"Exit: {reason}. Entry ${c['entry_price']:.2f} → Exit ${c['exit_price']:.2f}")
        new.append({"id": did, "ticker": d["ticker"], "sector": d.get("sections", {}).get("fundamentals", "")[:60],
                     "lesson": " | ".join(parts), "pnl_pct": c["pnl_pct"], "created": c["exit_date"]})
    return new


def _format_lessons(state: dict, ticker: str) -> str:
    """Format recent lessons for injection into agent context.
    Prioritizes: same ticker > recent > diverse outcomes."""
    lessons = state.get("lessons", [])
    if not lessons:
        return ""
    same = [l for l in lessons if l["ticker"] == ticker]
    other = [l for l in lessons if l["ticker"] != ticker]
    # Show up to 3 same-ticker lessons + up to 7 recent others = 10 max
    selected = same[-3:] + other[-7:]   # newest are last
    if not selected:
        return ""
    lines = ["--- Past Trade Lessons (learn from these outcomes) ---"]
    for l in selected:
        lines.append(f"- {l['lesson']}")
    return "\n".join(lines)


# ---- enrichment: live fundamental + news context ------------------------------------
TAURIC_BASE = "https://api.tauric.ai/v1"


def _tauric_get(path: str, params: dict | None = None) -> dict | list | None:
    """One Tauric API call. Returns parsed JSON or None on any failure."""
    import urllib.request, urllib.parse  # noqa: E401
    key = os.environ.get("TAURIC_API_KEY")
    if not key:
        return None
    url = f"{TAURIC_BASE}{path}"
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read())
    except Exception:  # noqa: BLE001
        return None


def _fmt_financials(data: dict | list | None, label: str) -> str:
    if not data:
        return ""
    rows = data.get("data") if isinstance(data, dict) else data
    if not rows or not isinstance(rows, list):
        return ""
    lines = [f"\n{label}:"]
    for item in rows[:4]:
        period = item.get("period_end", item.get("fiscal_period", ""))
        item_lines = item.get("lines") or []
        if not item_lines:
            continue
        lines.append(f"  Period ending {period}:")
        for entry in item_lines:
            name = entry.get("line", "")
            val = entry.get("value")
            if name and val is not None:
                if abs(val) >= 1e9:
                    lines.append(f"    {name}: ${val/1e9:.1f}B")
                elif abs(val) >= 1e6:
                    lines.append(f"    {name}: ${val/1e6:.0f}M")
                else:
                    lines.append(f"    {name}: {val}")
    return "\n".join(lines) if len(lines) > 1 else ""


def fetch_fundamentals(symbol: str) -> str:
    """Pull fundamentals, analyst data, news, and insider activity.
    Tries Tauric API first (richer data, free tier), falls back to yfinance."""
    parts = []

    # --- Tauric path ---
    profile = _tauric_get(f"/securities/{symbol}/profile")
    if profile:
        parts.append("--- Company Profile ---")
        for k in ("name", "sector", "industry", "market_cap", "shares_outstanding", "description"):
            v = profile.get(k)
            if v:
                parts.append(f"{k}: {v}" if k != "description" else f"{k}: {str(v)[:500]}")

        analyst = _tauric_get(f"/securities/{symbol}/analyst")
        if analyst:
            parts.append("\n--- Analyst Consensus ---")
            for k in ("recommendation", "target_low", "target_mean", "target_high",
                       "trailing_eps", "forward_eps", "num_analysts"):
                v = analyst.get(k)
                if v is not None:
                    parts.append(f"{k}: {v}")

        inc = _tauric_get(f"/securities/{symbol}/financials", {"statement": "income_statement", "period_type": "quarterly", "limit": "4"})
        parts.append(_fmt_financials(inc, "Income Statement (recent quarters)"))

        bs = _tauric_get(f"/securities/{symbol}/financials", {"statement": "balance_sheet", "period_type": "quarterly", "limit": "1"})
        parts.append(_fmt_financials(bs, "Balance Sheet (latest)"))

        news = _tauric_get("/news", {"instrument": symbol, "limit": "10"})
        if isinstance(news, dict):
            news = news.get("data") or news.get("articles") or news.get("results")
        if news:
            parts.append("\n--- Recent News ---")
            for a in (news if isinstance(news, list) else [])[:10]:
                title = a.get("title", "")
                sentiment = a.get("sentiment", "")
                parts.append(f"- {title}" + (f" [{sentiment}]" if sentiment else ""))

        insiders_resp = _tauric_get(f"/securities/{symbol}/insider-transactions", {"limit": "10"})
        if isinstance(insiders_resp, dict) and insiders_resp.get("data"):
            # Only show actual buys/sells (P=purchase, S=sale), skip tax withholdings (F) and grants (A)
            trades = [tx for tx in insiders_resp["data"] if tx.get("code") in ("P", "S")]
            if trades:
                parts.append("\n--- Recent Insider Trades (buys/sells only) ---")
                for tx in trades[:8]:
                    direction = "BOUGHT" if tx.get("acquired_disposed") == "A" else "SOLD"
                    parts.append(f"- {direction} {tx.get('shares', '?')} shares @ ${tx.get('price', '?')} ({tx.get('transaction_date', '')})")

        inst_resp = _tauric_get(f"/securities/{symbol}/institutional-holders", {"limit": "5"})
        if isinstance(inst_resp, dict) and inst_resp.get("data"):
            total_inst_shares = sum(h.get("shares", 0) for h in inst_resp["data"])
            if total_inst_shares:
                parts.append(f"\n--- Top 5 Institutional Holders (total: {total_inst_shares:,.0f} shares) ---")

    # --- yfinance fallback ---
    if not parts:
        try:
            import yfinance as yf
            t = yf.Ticker(symbol)
            info = t.info or {}
            fields = {
                "sector": info.get("sector"), "industry": info.get("industry"),
                "marketCap": info.get("marketCap"), "currentPrice": info.get("currentPrice"),
                "trailingPE": info.get("trailingPE"), "forwardPE": info.get("forwardPE"),
                "trailingEps": info.get("trailingEps"), "forwardEps": info.get("forwardEps"),
                "revenueGrowth": info.get("revenueGrowth"), "earningsGrowth": info.get("earningsGrowth"),
                "profitMargins": info.get("profitMargins"), "returnOnEquity": info.get("returnOnEquity"),
                "debtToEquity": info.get("debtToEquity"), "freeCashflow": info.get("freeCashflow"),
                "beta": info.get("beta"), "dividendYield": info.get("dividendYield"),
                "52wHigh": info.get("fiftyTwoWeekHigh"), "52wLow": info.get("fiftyTwoWeekLow"),
                "targetMeanPrice": info.get("targetMeanPrice"),
                "analystRec": info.get("recommendationKey"),
                "numAnalysts": info.get("numberOfAnalystOpinions"),
                "shortFloat": info.get("shortPercentOfFloat"),
                "insiderHeld": info.get("heldPercentInsiders"),
                "instHeld": info.get("heldPercentInstitutions"),
            }
            parts = [f"{k}: {v}" for k, v in fields.items() if v is not None]
            news = t.news or []
            headlines = []
            for n in news[:8]:
                title = (n.get("content") or n).get("title") if isinstance(n, dict) else None
                if title:
                    headlines.append(title)
            if headlines:
                parts.append("\nRecent headlines:\n" + "\n".join(f"- {h}" for h in headlines))
        except Exception:  # noqa: BLE001
            pass

    return "\n".join(p for p in parts if p)


# ---- running TradingAgents ---------------------------------------------------------
def _clip(text, n: int = CLIP) -> str:
    s = (text or "").strip() if isinstance(text, str) else ""
    return s if len(s) <= n else s[:n].rstrip() + "\n…[trimmed]"


def _sections(fs: dict) -> dict:
    ids = fs.get("investment_debate_state") or {}
    rds = fs.get("risk_debate_state") or {}
    out = {
        "market": fs.get("market_report"), "sentiment": fs.get("sentiment_report"), "news": fs.get("news_report"),
        "fundamentals": fs.get("fundamentals_report"), "bull": ids.get("bull_history"), "bear": ids.get("bear_history"),
        "research_plan": fs.get("investment_plan"), "trader": fs.get("trader_investment_plan"),
        "risk_aggressive": rds.get("aggressive_history"), "risk_conservative": rds.get("conservative_history"),
        "risk_neutral": rds.get("neutral_history"), "final": fs.get("final_trade_decision"),
    }
    return {k: _clip(v) for k, v in out.items() if v}


def is_quota_error(err: str | None) -> bool:
    return bool(err) and any(m in err.lower() for m in QUOTA_MARKERS)


def is_infrastructure_failure(dec: dict) -> bool:
    """A run that failed before any model call completed told us nothing about
    the stock, so it is logged as an error rather than recorded as a decision."""
    return bool(dec.get("error")) and dec.get("tokens_in", 0) == 0 and dec.get("tokens_out", 0) == 0


def action_for(rating: str) -> str:
    return {"Buy": "buy", "Overweight": "buy", "Sell": "sell", "Underweight": "sell"}.get(rating, "hold")


def portfolio_context(account: dict | None):
    from tradingagents.portfolio import PortfolioContext, Position
    if not account:
        return PortfolioContext(cash=RULES.start_cash, currency="USD", positions=[])
    return PortfolioContext(cash=round(account["cash"], 2), currency="USD",
                            positions=[Position(ticker=p["ticker"], quantity=round(p["shares"], 4),
                                                average_price=round(p["entry_price"], 2)) for p in account["positions"]])


def analyze(row: dict, data_date, account: dict | None, max_usd: float = MAX_RUN_USD,
            state: dict | None = None) -> dict:
    """One paid TradingAgents analysis. Always returns a decision record, even
    when the run fails or is stopped by the budget guard (then `error` is set)."""
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    ticker = row["ticker"]
    symbol = prices.yf_symbol(ticker)
    date = pd.Timestamp(data_date).strftime("%Y-%m-%d")
    work = Path(tempfile.mkdtemp(prefix="ta_"))
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg.update(TA_LIMITS)
    cfg.update({"llm_provider": "openai", "deep_think_llm": MODELS["deep"], "quick_think_llm": MODELS["quick"],
                "holding_period_days": RULES.hold_days, "benchmark_ticker": "SPY",
                # Each analysis stands alone: no carried-over memory log (its reflection calls cost tokens).
                "results_dir": str(work / "logs"), "data_cache_dir": str(work / "cache"),
                "memory_log_path": str(work / "memory" / "trading_memory.md")})
    guard = BudgetGuard(max_usd, fallback_model=MODELS["deep"])
    fundamentals = fetch_fundamentals(symbol)
    lessons = _format_lessons(state, ticker) if state else ""
    t0, err, fs, rating = time.time(), None, {}, "REVIEW"
    try:
        ta = TradingAgentsGraph(debug=False, config=cfg, callbacks=[guard])
        extra_context = ""
        if fundamentals:
            extra_context += f"\n\n--- Live Fundamentals ---\n{fundamentals}"
        if lessons:
            extra_context += f"\n\n{lessons}"
        if row.get("context"):
            extra_context += f"\n\n{row['context']}"
        if extra_context:
            _orig_create = ta.create_run_state
            def _enriched_create(*a, **kw):
                st = _orig_create(*a, **kw)
                st["instrument_context"] = (st.get("instrument_context") or "") + extra_context
                return st
            ta.create_run_state = _enriched_create
        fs, rating = ta.propagate(symbol, date, portfolio=portfolio_context(account))
    except BudgetExceeded as e:
        err = str(e)
    except Exception as e:  # noqa: BLE001 - one bad ticker must not stop the day's job
        err = f"{type(e).__name__}: {e}"[:300]
    tin, tout = guard.tokens
    return {
        "id": f"{ticker}:{date}", "ticker": ticker, "symbol": symbol, "name": row.get("asset_name"),
        "member": row.get("member"), "member_id": row.get("member_id") or _slug(row.get("member")),
        "chamber": row.get("chamber"), "party": row.get("party"), "filing_date": row.get("filing_date"),
        "tx_date": row.get("tx_date"), "amount_raw": row.get("amount_raw"), "source_url": row.get("source_url"),
        "data_date": date, "run_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M"),
        "rating": rating if not err else "REVIEW", "action": action_for(rating) if not err else "hold", "error": err,
        "source": row.get("source", "congress"),
        "stats_rec": row.get("rec"), "stats_score": row.get("score"), "stats_confidence": row.get("confidence"),
        "cost_usd": round(guard.usd, 4), "tokens_in": tin, "tokens_out": tout, "seconds": round(time.time() - t0),
        "models": dict(MODELS), "model_usage": {m: v for m, v in guard.by_model.items()},
        "sections": _sections(fs) if fs else {},
    }


# ---- accounts and export -------------------------------------------------------------
def load_closes() -> pd.DataFrame:
    return prices.load_prices()


def _agent_decisions(state: dict) -> list[dict]:
    out = []
    for i, d in enumerate(state["decisions"]):
        # Options-desk ratings are traded as options in that desk's own ledger.
        if d["action"] in ("buy", "sell") and d.get("source") != "options":
            size = POSITION_TIERS.get(d.get("rating"), RULES.position_usd)
            out.append({"id": d["id"], "symbol": d["symbol"], "ticker": d["ticker"], "action": d["action"],
                        "data_date": d["data_date"], "priority": -i, "position_usd": size})
    return out


def simulate_accounts(state: dict, closes: pd.DataFrame) -> dict:
    agent_d, stats_d = _agent_decisions(state), state["stats_picks"]
    dates = [d["data_date"] for d in agent_d + stats_d]
    start = min(dates) if dates else None
    a = paper.simulate(agent_d, closes, RULES, start)
    s = paper.simulate([{**p, "priority": p.get("score", 0)} for p in stats_d], closes, RULES, start)
    spy = paper.benchmark_curve(closes, "SPY", start, RULES.start_cash) if start else []
    return {"agents": a, "stats": s, "spy": spy, "start": start}


def _clean(o):
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if not math.isfinite(float(o)) else float(o)
    if isinstance(o, np.integer):
        return int(o)
    return o


def export(state: dict, closes: pd.DataFrame, now: pd.Timestamp, note: str = "") -> dict:
    acc = simulate_accounts(state, closes)
    est = estimate_run_cost(state)
    ok, why = can_run(state, now, est)
    trial = in_trial(now)
    spent = state.get("trial_usd", 0.0) if trial else month_spent(state, now)
    led = state["ledger"].get(month_key(now), {"runs": 0, "tokens_in": 0, "tokens_out": 0})
    outcomes = {**acc["agents"]["outcomes"]}
    decisions = []
    for d in reversed(state["decisions"]):
        if d.get("error"):
            o = {"status": "none", "note": "Run stopped before finishing: no trade."}
        elif d.get("source") == "options":
            o = {"status": "none", "note": "Traded on the options desk."}
        else:
            o = outcomes.get(d["id"]) or {"status": "none", "note": "Hold: no trade." if d["action"] == "hold" else "No trade."}
        age = (pd.Timestamp(now).normalize() - pd.Timestamp(d["run_at"]).normalize()).days
        decisions.append({**d, "outcome": o, "age_days": age})
    eq = {e["date"]: e["value"] for e in acc["agents"]["equity"]}
    st = {e["date"]: e["value"] for e in acc["stats"]["equity"]}
    sp = {e["date"]: e["value"] for e in acc["spy"]}
    days = sorted(set(eq) | set(st) | set(sp))
    series = [{"date": d, "agents": eq.get(d), "stats": st.get(d), "spy": sp.get(d)} for d in days]
    spy_last = acc["spy"][-1]["value"] if acc["spy"] else RULES.start_cash
    out = {
        "generated": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M"),
        "data_date": pd.Timestamp(closes.index.max()).strftime("%Y-%m-%d"), "start": acc["start"],
        "rules": {"start_cash": RULES.start_cash, "position_usd": RULES.position_usd, "max_positions": RULES.max_positions,
                  "hold_days": RULES.hold_days, "slippage": RULES.slippage},
        "models": dict(MODELS), "note": note,
        "lessons": len(state.get("lessons", [])),
        "budget": {"cap": options.TRIAL["cap_usd"] if trial else MONTHLY_CAP_USD,
                   "period": "options trial" if trial else "this month", "month": month_key(now), "spent": round(spent, 4), "runs": led.get("runs", 0),
                   "tokens_in": led.get("tokens_in", 0), "tokens_out": led.get("tokens_out", 0),
                   "est_run": round(est, 4), "can_run": ok, "paused_because": "" if ok else why},
        "accounts": {"agents": {**paper.summarize(acc["agents"], RULES.start_cash),
                                "edge": paper.edge_stats(acc["agents"]["closed"]),
                                "positions": acc["agents"]["positions"], "closed": acc["agents"]["closed"]},
                     "stats": {**paper.summarize(acc["stats"], RULES.start_cash),
                               "edge": paper.edge_stats(acc["stats"]["closed"]),
                               "positions": acc["stats"]["positions"], "closed": acc["stats"]["closed"]},
                     "spy": {"value": spy_last, "return": spy_last / RULES.start_cash - 1}},
        "series": series, "decisions": decisions,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(_clean(out), separators=(",", ":")), encoding="utf-8")
    return out


# ---- the daily entry point --------------------------------------------------------------
def run_daily(picks: dict | None, closes: pd.DataFrame | None = None, now: pd.Timestamp | None = None,
              max_runtime_s: int = 2400) -> dict:
    """Register today's stats picks, run the analyses the budget allows, update
    both paper accounts and write the private export. Safe to run with no API
    key or no TradingAgents install: it then only updates the accounts."""
    now = pd.Timestamp(now or pd.Timestamp.now())
    closes = load_closes() if closes is None else closes
    data_date = closes.index.max()
    rows = (picks or {}).get("rows", [])
    state = load_state()
    new_picks = register_stats_picks(state, rows, data_date)
    ran, note = [], ""
    if not os.environ.get("OPENAI_API_KEY"):
        note = "No OPENAI_API_KEY is set, so no new analyses ran. The accounts were still updated."
    else:
        try:
            import tradingagents  # noqa: F401
        except ImportError:
            note = "TradingAgents is not installed, so no new analyses ran."
    if not note and rows:
        started = time.time()
        acc = simulate_accounts(state, closes)
        held = {p["symbol"] for p in acc["agents"]["positions"]}
        closed_ids = {c["decision_id"] for c in acc["agents"]["closed"]}
        # feedback loop: learn from closed positions before new analyses
        book = state.setdefault("options", options.new_book())
        new_lessons = build_lessons(state, acc["agents"]["closed"]) + options.lessons(book, {x["id"] for x in state.get("lessons", [])})
        if new_lessons:
            state.setdefault("lessons", []).extend(new_lessons)
            state["lessons"] = state["lessons"][-MAX_LESSONS:]
        recent = {d["ticker"]: d for d in state["decisions"] if not d.get("error")
                  and (pd.Timestamp(data_date) - pd.Timestamp(d["data_date"])).days <= 5}
        for dec in recent.values():             # a rating from this week is reused, not paid for again
            options.attach(book, dec)
        all_candidates = plan_runs({
            "congress": select_candidates(rows, state, data_date, held, closed_ids),
            "options": options.agent_rows(book),
            "watchlist": select_watchlist_candidates(state, data_date, held, closed_ids),
        }, state, data_date, {**SLOTS, "options": options.TRIAL["reviews_per_day"]} if in_trial(now) else SLOTS)
        failures = 0
        for row in all_candidates:
            est = estimate_run_cost(state)
            ok, why = can_run(state, now, est)
            if not ok:
                note = f"Paused: {why}"
                break
            if time.time() - started > max_runtime_s:
                note = "Stopped early: the daily time limit was reached."
                break
            dec = analyze(row, data_date, acc["agents"], max_usd=min(MAX_RUN_USD, budget_left(state, now)), state=state)
            if dec["error"]:
                state["errors"] = (state["errors"] + [{"at": dec["run_at"], "ticker": dec["ticker"], "error": dec["error"]}])[-50:]
            if is_infrastructure_failure(dec):
                failures += 1
                if is_quota_error(dec["error"]):
                    note = "OpenAI says the account has no credits left, so no analyses ran. Add credits and the next run resumes."
                    break
                if failures >= MAX_CONSECUTIVE_FAILURES:
                    note = f"Stopped after {failures} failed runs in a row: {dec['error']}"
                    break
                continue
            failures = 0
            if not any(x["id"] == dec["id"] for x in state["decisions"]):
                state["decisions"].append(dec)
            options.attach(book, dec)
            add_to_ledger(state, now, dec["cost_usd"], dec["tokens_in"], dec["tokens_out"])
            ran.append(dec)
            save_state(state)                      # crash-safe: spend is recorded as soon as it happens
            acc = simulate_accounts(state, closes)  # next run sees any new position
    save_state(state)
    options.export(state.setdefault("options", options.new_book()))
    out = export(state, closes, now, note)
    return {"ran": [(d["ticker"], d["rating"], d["cost_usd"]) for d in ran], "new_stats_picks": new_picks,
            "budget": out["budget"], "note": note}


# ---- command line --------------------------------------------------------------------------
def _latest_rows() -> list[dict]:
    for p in (PRIVATE / "recs.json", ROOT / "web" / "public" / "picks" / "recs.json"):
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8")).get("rows", [])
    return []


def main(argv: list[str]) -> None:
    cmd = argv[0] if argv else "status"
    now = pd.Timestamp.now()
    if cmd == "analyze" and len(argv) >= 2:
        ticker = argv[1].upper()
        max_usd = float(argv[argv.index("--max-usd") + 1]) if "--max-usd" in argv else MAX_RUN_USD
        sym = prices.yf_symbol(ticker)
        print(f"refreshing prices for {sym} and SPY ...", flush=True)
        prices.refresh([sym, "SPY"])
        closes = load_closes()
        data_date = closes.index.max()
        rows = [r for r in _latest_rows() if r.get("ticker") == ticker and r.get("side") == "buy"]
        row = max(rows, key=lambda r: r.get("score") or 0) if rows else {"ticker": ticker, "member": "manual run"}
        state = load_state()
        ok, why = can_run(state, now, min(max_usd, estimate_run_cost(state)))
        if not ok:
            raise SystemExit(f"Refusing to run: {why}")
        acc = simulate_accounts(state, closes)
        print(f"analyzing {ticker} as of {data_date.date()} with {MODELS} (ceiling ${max_usd:.2f}) ...", flush=True)
        dec = analyze(row, data_date, acc["agents"], max_usd=max_usd, state=state)
        if is_infrastructure_failure(dec):
            raise SystemExit(f"The run failed before any model call completed (nothing spent, nothing recorded): {dec['error']}")
        if not any(x["id"] == dec["id"] for x in state["decisions"]):
            state["decisions"].append(dec)
        add_to_ledger(state, now, dec["cost_usd"], dec["tokens_in"], dec["tokens_out"])
        save_state(state)
        export(state, closes, now)
        print(json.dumps({k: dec[k] for k in ("ticker", "data_date", "rating", "action", "error", "cost_usd", "tokens_in",
                                              "tokens_out", "seconds", "model_usage")}, indent=1, default=float))
        print("sections:", {k: len(v) for k, v in dec["sections"].items()})
    else:
        state = load_state()
        closes = load_closes()
        out = export(state, closes, now)
        print(json.dumps({"budget": out["budget"], "accounts": {k: {kk: vv for kk, vv in v.items() if not isinstance(vv, list)}
                                                                 for k, v in out["accounts"].items()},
                          "decisions": [(d["ticker"], d["data_date"], d["rating"], d["outcome"]["status"]) for d in out["decisions"]]},
                         indent=1, default=float))


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])
