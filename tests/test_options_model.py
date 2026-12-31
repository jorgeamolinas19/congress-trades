import numpy as np
import pandas as pd
import pytest

from congress import options_model as om


def test_black_scholes_parity_and_known_value():
    c, p = om.bs(100, 100, 1, 0.2, "Call", 0.05), om.bs(100, 100, 1, 0.2, "Put", 0.05)
    assert c == pytest.approx(10.4506, abs=1e-3)
    assert c - p == pytest.approx(100 - 100 * np.exp(-0.05), abs=1e-9)
    assert om.bs(110, 100, 0, 0.2, "Call") == pytest.approx(10)
    assert om.delta(100, 100, 1, 0.2, "Call", 0.05) == pytest.approx(0.6368, abs=1e-3)


@pytest.mark.parametrize("kind", ["Call", "Put"])
def test_implied_vol_round_trips_and_rejects_impossible_prices(kind):
    price = float(om.bs(100, 105, 0.12, 0.37, kind))
    assert om.implied_vol(price, 100, 105, 0.12, kind) == pytest.approx(0.37, abs=1e-4)
    assert om.implied_vol(200, 100, 105, 0.12, kind) is None


@pytest.mark.parametrize("kind", ["Call", "Put"])
@pytest.mark.parametrize("structure", om.STRUCTURES)
def test_replay_earns_the_risk_free_rate_when_options_are_fair_and_free_to_trade(kind, structure, monkeypatch):
    """Stock drifts at the risk-free rate, options are priced at its true volatility,
    no slippage: any exit rule must then average (almost) nothing."""
    monkeypatch.setattr(om, "SLIP", 0.0)
    n, vol, dt = 60_000, 0.3, 7 / 5 / 365
    z = np.random.default_rng(1).standard_normal((n, om.HOLD))
    path = 100 * np.exp(np.cumsum((om.RATE - vol**2 / 2) * dt + vol * np.sqrt(dt) * z, axis=1))
    spot = np.column_stack([np.full(n, 100.0), path])
    pnl = om.replay(spot, np.full_like(spot, vol), kind, structure)["pnl"]
    assert abs(pnl.mean()) < 3.5 * pnl.std() / np.sqrt(n) + 0.004


def test_replay_exits_at_the_first_target_or_stop_and_charges_slippage():
    flat = np.full((1, om.HOLD + 1), 100.0)
    vol = np.full_like(flat, 0.3)
    jump, crash = flat.copy(), flat.copy()
    jump[:, 3:], crash[:, 5:] = 120, 80
    up, down, still = (om.replay(s, vol, "Call", "long") for s in (jump, crash, flat))
    assert up["days"][0] == 3 and up["pnl"][0] >= om.TAKE
    assert down["days"][0] == 5 and down["pnl"][0] <= om.STOP
    assert still["pnl"][0] < 0


def test_signals_never_use_later_prices():
    rng = np.random.default_rng(0)
    px = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0.0005, 0.015, (600, 30)), axis=0)),
                      index=pd.bdate_range("2020-01-01", periods=600), columns=[f"S{i}" for i in range(30)])
    full, cut = om.signals(px), om.signals(px.iloc[:500])
    assert any(v.to_numpy().any() for v in cut.values())
    for k in full:
        pd.testing.assert_frame_equal(full[k].iloc[:500], cut[k])


def test_a_setup_passes_only_if_every_part_of_the_rule_holds():
    ok = {"mean_first": 0.02, "mean_second": 0.01, "excess": 0.03, "t_excess": 3.0}
    assert om.passes(ok)
    for bad in ({"mean_first": -0.01}, {"mean_second": -0.01}, {"t_excess": 2.0}, {"excess": -0.01}):
        assert not om.passes({**ok, **bad})
