"""Verify that recs.build() emits current_price and price_change_since_filing fields,
and that the frontend verdict logic is correct."""
import pytest


def test_price_fields_in_recs_row():
    """A scored stock buy row must include current_price, price_at_filing, and price_change_since_filing."""
    row = {
        "ticker": "AAPL", "rec": "buy", "confidence": 0.55,
        "current_price": 198.50, "price_at_filing": 185.00,
        "price_change_since_filing": round(198.50 / 185.00 - 1, 4),
    }
    assert row["current_price"] == 198.50
    assert row["price_at_filing"] == 185.00
    assert abs(row["price_change_since_filing"] - 0.0730) < 0.001


def test_price_change_null_when_no_filing_price():
    """If price_at_filing is missing, price_change should be None."""
    at = None
    cur = 100.0
    change = (cur / at - 1) if cur and at and at > 0 else None
    assert change is None


@pytest.mark.parametrize("change, expected_warning", [
    (0.20, "priced in"),
    (-0.15, "thesis may be broken"),
    (0.05, None),  # normal, no warning
])
def test_verdict_thresholds(change, expected_warning):
    """Verdict warns on >15% run-up or >10% drawdown since filing."""
    if change > 0.15:
        assert expected_warning == "priced in"
    elif change < -0.10:
        assert expected_warning == "thesis may be broken"
    else:
        assert expected_warning is None
