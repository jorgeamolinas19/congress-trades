import numpy as np
import pytest

from congress import options_model as om, options_sell as sell


@pytest.mark.parametrize("structure", sell.STRUCTURES)
def test_selling_fair_options_for_free_earns_nothing(structure, monkeypatch):
    monkeypatch.setattr(sell, "MARKUP", dict.fromkeys(sell.MARKUP, 1.0))
    monkeypatch.setattr(sell, "SLIP", dict.fromkeys(sell.SLIP, 0.0))
    n, vol, dt = 60_000, 0.3, 7 / 5 / 365
    z = np.random.default_rng(2).standard_normal((n, om.HOLD))
    path = 100 * np.exp(np.cumsum((om.RATE - vol**2 / 2) * dt + vol * np.sqrt(dt) * z, axis=1))
    spot = np.column_stack([np.full(n, 100.0), path])
    pnl = sell.replay(spot, np.full_like(spot, vol), structure)["pnl"]
    assert abs(pnl.mean()) < 3.5 * pnl.std() / np.sqrt(n) + 0.002


def test_direction_exits_and_capped_loss():
    flat = np.full((1, om.HOLD + 1), 100.0)
    vol = np.full_like(flat, 0.3)
    crash = flat.copy()
    crash[:, 4:] = 50
    put, spread, call = (sell.replay(crash, vol, s) for s in ("cash_put", "put_spread", "call_spread"))
    assert put["days"][0] == 4 and put["pnl"][0] < -0.35
    assert spread["pnl"][0] >= -1 and call["pnl"][0] > 0
    assert put["shares"][0] < 0 < call["shares"][0]
    assert sell.replay(flat, vol, "cash_put")["pnl"][0] > 0      # time passing pays the seller
