import pandas as pd
import pytest

from congress import intraday as i


def bars(day, rows, start="09:30"):
    ix = pd.date_range(f"{day} {start}", periods=len(rows), freq="5min", tz="America/New_York")
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close", "Volume"], index=ix, dtype=float)


UP = (100, 102, 99, 101, 1)     # first bar rose: buy above 102, stop at 99


@pytest.mark.parametrize("rest, entry, out, reason", [
    ([(101, 103, 101, 103, 1), (103, 106, 103, 105, 1)], 102, 105, "close"),
    ([(104, 105, 103, 104, 1)], 104, 104, "close"),                                 # gapped past the trigger: worse fill
    ([(101, 103, 100, 102, 1), (98, 98, 97, 97, 1)], 102, 98, "stop"),              # gapped past the stop: worse exit
    ([(101, 103, 98, 103, 1), (103, 110, 103, 110, 1)], 102, 99, "stop"),           # touched both: assume stopped
])
def test_opening_breakout(rest, entry, out, reason):
    t = i.opening_trade(bars("2026-12-30", [UP] + rest))
    assert (t["entry"], t["exit"], t["reason"]) == (entry, out, reason)
    assert t["ret"] == pytest.approx(out / entry - 1 - 2 * i.COST["opening_range"])


def test_breakout_shorts_mirror_and_untriggered_days_are_no_trade():
    t = i.opening_trade(bars("2026-12-30", [(101, 102, 99, 100, 1), (100, 100, 98, 98, 1), (98, 98, 94, 95, 1)]))
    assert t["side"] == -1 and t["entry"] == 99 and t["ret"] > 0.03
    assert i.opening_trade(bars("2026-12-30", [UP, (101, 101.5, 100, 101, 1)])) is None


def test_last_half_hour_follows_the_morning_and_skips_early_closes():
    full = bars("2026-12-30", [(100, 101, 99, 101, 1)] * 72 + [(101, 104, 101, 103, 1)] * 6)
    assert i.closing_trade(full, 100)["side"] == 1 and i.closing_trade(full, 102)["side"] == -1
    assert i.closing_trade(full.iloc[:42], 100) is None


def test_volume_ranking_uses_only_earlier_days(monkeypatch):
    monkeypatch.setattr(i, "PICKS", 1)
    days = [str(d.date()) for d in pd.bdate_range("2026-12-01", periods=i.VOL_DAYS + 2)]
    def stock(vols):
        return pd.concat([bars(d, [(100, 102, 99, 101, v), (101, 103, 101, 103, 1)]) for d, v in zip(days, vols)])
    n = i.VOL_DAYS
    data = {"SPY": stock([1] * (n + 2)), "QQQ": stock([1] * (n + 2)),
            "BUSY": stock([10] * n + [50, 10]), "LATER": stock([10] * n + [10, 9999])}
    out = i.score(data, days)
    assert list(out) == days[-2:]                                       # warm-up days are not scored
    assert out[days[n]]["opening_range"]["trades"][0]["ticker"] == "BUSY"


def test_pass_mark_needs_enough_live_days_and_a_positive_replay():
    good = {"days": 20, "mean_day": 0.002, "t": 2.5}
    assert i.passed(good, good)
    assert not i.passed(good, {**good, "days": 19})
    assert not i.passed(good, {**good, "t": 1.5})
    assert not i.passed({**good, "mean_day": -0.001}, good)
    assert not i.passed(good, {"days": 0, "trades": 0})
