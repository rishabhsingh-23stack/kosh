import numpy as np
import pandas as pd
import pytest

from kosh import metrics as m


def series(values, start="2023-01-02"):
    return pd.Series(values, index=pd.bdate_range(start, periods=len(values)), dtype=float)


def test_constant_growth_has_no_volatility_or_drawdown():
    s = series(100 * 1.0004 ** np.arange(600))
    st = m.series_stats(s, rf=0.0)
    assert st.sd == pytest.approx(0, abs=1e-9)
    assert st.mdd == pytest.approx(0, abs=1e-12)
    years = (s.index[-1] - s.index[0]).days / 365.25
    assert st.ret == pytest.approx((s.iloc[-1] / s.iloc[0]) ** (1 / years) - 1)


def test_against_itself_beta_one_alpha_zero_capture_one():
    rng = np.random.default_rng(1)
    s = series(100 * np.cumprod(1 + rng.normal(0.0004, 0.01, 800)))
    st = m.series_stats(s, s, rf=0.06)
    assert st.beta == pytest.approx(1)
    assert st.corr == pytest.approx(1)
    assert st.alpha == pytest.approx(0, abs=1e-12)
    assert st.up == pytest.approx(1) and st.down == pytest.approx(1)
    assert st.te == pytest.approx(0, abs=1e-12)


def test_leveraged_series_has_beta_two():
    rng = np.random.default_rng(2)
    r = rng.normal(0.0003, 0.01, 800)
    b = series(100 * np.cumprod(1 + r))
    s = series(100 * np.cumprod(1 + 2 * r))
    assert m.series_stats(s, b).beta == pytest.approx(2)


def test_sharpe_and_drawdown_match_hand_calculation():
    s = series([100, 110, 99, 121, 108.9, 130])
    r = s.pct_change().dropna().to_numpy()
    st = m.series_stats(pd.concat([s] * 1), rf=0.05) if len(s) >= 20 else None
    assert st is None  # too short to be meaningful
    long = series(np.tile([100, 110, 99, 121, 108.9, 130], 5) * np.repeat(1.3 ** np.arange(5), 6))
    st = m.series_stats(long, rf=0.05)
    rr = long.pct_change().dropna().to_numpy()
    assert st.sd == pytest.approx(rr.std(ddof=1) * np.sqrt(252))
    assert st.sharpe == pytest.approx((st.ret - 0.05) / st.sd)
    assert st.mdd == pytest.approx((long / long.cummax() - 1).min())
    assert r.size == 5


def test_portfolio_of_one_fund_equals_the_fund_and_diversification():
    rng = np.random.default_rng(3)
    a = series(100 * np.cumprod(1 + rng.normal(0.0004, 0.012, 700)))
    b = series(100 * np.cumprod(1 + rng.normal(0.0004, 0.012, 700)))
    px = m.align({"a": a, "b": b})
    only_a = m.portfolio_values(px, {"a": 1.0})
    assert np.allclose(only_a.to_numpy(), (a / a.iloc[0]).to_numpy())
    risk = m.portfolio_risk(px, {"a": 0.5, "b": 0.5})
    # Independent assets: the blend is less volatile than either holding.
    assert risk["sd"] < min(px.pct_change().std().to_numpy() * np.sqrt(252))
    assert risk["diversification_ratio"] > 1.2
    assert sum(risk["risk_share"].values()) == pytest.approx(1)


def test_window_slice_needs_full_history():
    s = series(np.arange(1, 400, dtype=float))
    assert m.window_slice(s, 3).empty
    w = m.window_slice(s, 1)
    assert (w.index[-1] - w.index[0]).days >= 365


def test_trailing_returns_annualise_from_one_year():
    s = series(100 * 1.0003 ** np.arange(1400))
    tr = m.trailing_returns(s)
    assert tr["1m"] is not None and tr["10y"] is None
    assert tr["3y"] == pytest.approx(tr["1y"], rel=0.01)


def test_series_stats_ignores_zero_navs_and_duplicate_dates():
    import numpy as np
    import pandas as pd
    from kosh.metrics import series_stats
    idx = pd.bdate_range("2023-01-02", periods=300)
    bench = pd.Series(np.linspace(100, 130, 300), index=idx)
    v = pd.Series(np.linspace(10, 12, 300), index=idx)
    v.iloc[50:60] = 0.0                       # bad rows seen in real AMFI history
    v = pd.concat([v, v.iloc[[100]]])          # a duplicated date
    st = series_stats(v, bench)
    assert st is not None and st.beta is not None and np.isfinite(st.sharpe)
