import pandas as pd

from congress.recs import price_at_filing


def test_price_at_filing_uses_the_first_close_on_or_after_the_filing():
    s = pd.Series([10.0, None, 12.0], index=pd.to_datetime(["2026-10-01", "2026-10-02", "2026-10-05"]))
    assert price_at_filing(s, "2026-10-01") == 10.0
    assert price_at_filing(s, "2026-10-02") == 12.0    # no print that day: next close
    assert price_at_filing(s, "2026-10-04") == 12.0    # weekend filing
    assert price_at_filing(s, "2026-10-09") == 12.0    # filed after the last close
    assert price_at_filing(s.iloc[:0], "2026-10-01") is None
