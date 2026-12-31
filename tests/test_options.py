import copy

import pandas as pd
import pytest

from congress import agents, options as o, options_model as om

EXP, D0, D1 = "2027-02-19", "2026-12-30", "2026-12-31"


def q(name, strike, bid, ask, oi=500):
    return {"contract": name, "strike": strike, "bid": bid, "ask": ask, "volume": 10, "oi": oi}


def quotes(date, spot=100.0, long=(4.9, 5.1), short=(1.9, 2.1), earnings="2027-03-03"):
    return {"symbol": "AAA", "expiry": EXP, "spot": spot, "date": date, "earnings": earnings,
            "Call": [q("L", 100, *long), q("S", 110, *short)], "Put": []}


def idea(**kw):
    out, why = o.build_idea("AAA", "trend_call", quotes(D0, **kw), model_vol=kw.pop("mv", 0.2), names={"AAA": "Triple A"})
    assert out, why
    return out


def test_expensive_volatility_becomes_a_spread_and_cheap_a_long_option():
    rich, _ = o.build_idea("AAA", "trend_call", quotes(D0), 0.20, {})
    cheap, _ = o.build_idea("AAA", "trend_call", quotes(D0), 0.50, {})
    assert (rich["structure"], cheap["structure"]) == ("spread", "long")
    # mid 5 - 2, plus a quarter of each 0.20-wide market and two fees
    assert rich["cost"] == pytest.approx(3 + 0.05 * 2 + 2 * o.FEE)
    assert rich["max_loss_usd"] + rich["max_gain_usd"] == pytest.approx(1000)
    assert rich["breakeven"] == pytest.approx(100 + rich["cost"])
    assert cheap["max_gain_usd"] is None


@pytest.mark.parametrize("kw, why", [
    ({"earnings": None}, "earnings date unknown"),
    ({"earnings": "2027-01-06"}, "earnings too soon"),
    ({"long": (4.0, 6.0)}, "illiquid options"),
    ({"long": (0.0, 0.0), "short": (0.0, 0.0)}, "no usable quotes"),
])
def test_bad_candidates_are_dropped_with_a_reason(kw, why):
    assert o.build_idea("AAA", "trend_call", quotes(D0, **kw), 0.2, {}) == (None, why)


def test_exit_comes_before_earnings_or_at_the_time_limit():
    assert o.exit_due("2026-12-30", "2027-03-03") == ("2027-01-28", om.HOLD)
    assert o.exit_due("2026-12-30", "2027-01-20")[0] == "2027-01-19"


def test_ideas_fill_only_on_quotes_dated_after_the_idea():
    t = idea()
    o.step_trade(t, quotes(D0), D1, None)
    assert t["status"] == "pending"
    o.step_trade(t, quotes(D1, spot=101, long=(5.4, 5.6)), D1, None)
    assert t["status"] == "open" and t["entry"]["date"] == D1
    assert t["entry"]["cost"] == pytest.approx(3.5 + 0.1 + 2 * o.FEE)
    assert t["mark"]["pnl_pct"] < 0      # crossing the spread costs money on day one


def opened():
    t = idea()
    o.step_trade(t, quotes(D1), D1, None)
    return t


@pytest.mark.parametrize("date, long, short, reason", [
    ("2027-01-05", (8.9, 9.1), (2.9, 3.1), "target"),
    ("2027-01-05", (1.4, 1.6), (0.2, 0.3), "stop"),
    ("2027-01-28", (4.9, 5.1), (1.9, 2.1), "time"),
])
def test_exits(date, long, short, reason):
    t = opened()
    o.step_trade(t, quotes(date, spot=104, long=long, short=short), date, None)
    assert t["status"] == "closed" and t["exit"]["reason"] == reason
    assert t["exit"]["pnl_usd"] == pytest.approx((t["exit"]["value"] - t["entry"]["cost"]) * 100)
    assert t["exit"]["shares_pct"] > 0


def test_missing_quotes_keep_the_trade_and_expiry_settles_it_at_intrinsic_value():
    t = opened()
    before = copy.deepcopy(t)
    o.step_trade(t, None, "2027-01-05", None)
    o.step_trade(t, quotes("2027-01-05", long=(0, 0), short=(0, 0)), "2027-01-05", None)
    assert t == before
    closes = pd.DataFrame({"AAA": [104.0, 90.0]}, index=pd.to_datetime([EXP, "2027-02-22"]))
    o.step_trade(t, None, "2027-02-22", closes)
    assert t["exit"]["reason"] == "expired" and t["exit"]["value"] == pytest.approx(4.0)


def test_a_worthless_option_is_marked_at_zero_not_skipped():
    t = opened()
    o.step_trade(t, quotes("2027-01-05", long=(0, 0.05), short=(0, 0.05)), "2027-01-05", None)
    assert t["exit"]["reason"] == "stop" and t["exit"]["pnl_pct"] == -1


def test_unfillable_ideas_are_dropped():
    t = idea()
    o.step_trade(t, None, "2027-01-02", None)
    assert t["status"] == "pending"
    o.step_trade(t, None, "2027-01-06", None)
    assert t["status"] == "dropped"


def closed(day, pnl):
    return {"status": "closed", "key": "k", "entry": {"date": day}, "exit": {"pnl_pct": pnl, "shares_pct": 0.0}}


def test_trade_label_needs_the_backtest_and_a_broad_positive_paper_record():
    days = [f"2027-01-{d:02d}" for d in range(1, 13)]
    good = [closed(d, p) for d in days for p in (0.3, 0.1, -0.2)]
    passed = {"results": {"k": {"passed": True}}}
    assert o.label("k", good, passed)[0] == "trade"
    assert o.label("k", good, {"results": {"k": {"passed": False}}})[0] == "paper"
    assert o.label("k", good, {"results": {}})[0] == "paper"
    assert o.label("k", good[:12], passed)[0] == "paper"                          # too few
    assert o.label("k", [closed(days[0], 0.1)] * 40, passed)[0] == "paper"        # one lucky day
    assert o.label("k", [closed(d, -0.1) for d in days * 3], passed)[0] == "paper"


def test_agent_slots_are_shared_and_not_reused_the_same_day():
    rows = {s: [{"ticker": f"{s}{i}", "source": s} for i in range(5)] for s in agents.SLOTS}
    state = agents.new_state()
    plan = agents.plan_runs(rows, state, D0)
    assert [r["source"] for r in plan] == ["congress", "options", "watchlist", "congress", "options", "congress"]
    state["decisions"] = [{"ticker": r["ticker"], "source": r["source"], "data_date": D0} for r in plan]
    assert agents.plan_runs(rows, state, D0) == []
    assert len(agents.plan_runs(rows, state, D1)) == 6


def test_agent_rating_attaches_closes_into_a_lesson_and_stays_out_of_the_stock_account():
    t = idea()
    book = {**o.new_book(), "trades": [t]}
    row = o.agent_rows(book)[0]
    assert "break even" in row["context"] and row["source"] == "options"
    dec = {"id": "AAA:x", "ticker": "AAA", "symbol": "AAA", "rating": "Buy", "action": "buy", "error": None,
           "data_date": D0, "source": "options"}
    o.attach(book, dec)
    assert t["agent"]["agrees"] is True and o.agent_rows(book) == []
    assert agents._agent_decisions({"decisions": [dec]}) == []
    o.step_trade(t, quotes(D1), D1, None)
    o.step_trade(t, quotes("2027-01-05", spot=108, long=(8.9, 9.1), short=(2.9, 3.1)), "2027-01-05", None)
    (lesson,) = o.lessons(book, set())
    assert "agents rated Buy" in lesson["lesson"] and "WIN" in lesson["lesson"]
    assert o.lessons(book, {t["id"]}) == []
