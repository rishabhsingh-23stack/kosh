"""Risk and return metrics.

Definitions (shown to users on the methodology page):

* Return: annualised (CAGR) over the window, from first to last value.
* Std dev: sample standard deviation of daily simple returns x sqrt(252).
* Downside deviation: root-mean-square of daily returns below the daily
  risk-free rate, x sqrt(252).
* Sharpe: (return - risk-free) / std dev.
* Sortino: (return - risk-free) / downside deviation.
* Max drawdown: largest peak-to-trough fall of the value series (negative).
* Beta, correlation, R squared: from daily returns against the benchmark.
* Alpha (Jensen): return - [rf + beta x (benchmark return - rf)].
* Tracking error: std dev of (fund - benchmark) daily returns x sqrt(252).
* Up / down capture: the fund's annualised return on benchmark up (down)
  days divided by the benchmark's annualised return on those days.

Series are aligned on the dates both have; a missing NAV is carried forward
from the previous trading day before aligning.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from .config import RISK_FREE, TRADING_DAYS


@dataclass
class Stats:
    ret: float
    sd: float
    downside: float
    sharpe: float
    sortino: float
    mdd: float
    beta: float | None = None
    alpha: float | None = None
    corr: float | None = None
    r2: float | None = None
    te: float | None = None
    up: float | None = None
    down: float | None = None

    def as_dict(self) -> dict:
        return {k: (None if v is None or not np.isfinite(v) else float(v)) for k, v in asdict(self).items()}


def window_slice(s: pd.Series, years: float) -> pd.Series:
    """The part of a date-indexed series inside the last `years` years.

    Starts at the last value on or before the cut-off date, so a 3-year window
    really covers 3 years. Returns an empty series if history is too short.
    """
    s = s.dropna().sort_index()
    if s.empty:
        return s
    end = s.index[-1]
    cut = end - pd.DateOffset(months=round(years * 12))
    before = s[s.index <= cut]
    if before.empty:
        # Allow a few days' slack for holidays at the start of the history.
        return s if (s.index[0] - cut).days <= 7 else s.iloc[0:0]
    return s[s.index >= before.index[-1]]


def _years(s: pd.Series) -> float:
    return (s.index[-1] - s.index[0]).days / 365.25


def _capture(r: np.ndarray, b: np.ndarray, mask: np.ndarray) -> float | None:
    k = int(mask.sum())
    if k == 0:
        return None
    fr = np.prod(1 + r[mask]) ** (TRADING_DAYS / k) - 1
    br = np.prod(1 + b[mask]) ** (TRADING_DAYS / k) - 1
    return float(fr / br) if br != 0 else None


def _clean(s: pd.Series) -> pd.Series:
    """Sorted, one value per date, positive values only (AMFI history has the odd 0 NAV)."""
    s = s.dropna()
    s = s[s > 0].sort_index()
    return s[~s.index.duplicated(keep="last")]


def series_stats(values: pd.Series, bench: pd.Series | None = None, rf: float = RISK_FREE) -> Stats | None:
    """Statistics for one value series (NAV or price), optionally against a benchmark."""
    values = _clean(values)
    if len(values) < 20:
        return None
    if bench is not None:
        df = pd.concat({"v": values, "b": _clean(bench)}, axis=1).sort_index()
        df = df[(df.index >= values.index[0]) & (df.index <= values.index[-1])].ffill().dropna()
        if len(df) < 20:
            bench = None
        else:
            values, bench = df["v"], df["b"]
    yrs = _years(values)
    if yrs <= 0:
        return None
    r = values.pct_change().to_numpy()[1:]
    ret = (values.iloc[-1] / values.iloc[0]) ** (1 / yrs) - 1
    sd = r.std(ddof=1) * np.sqrt(TRADING_DAYS)
    rf_d = (1 + rf) ** (1 / TRADING_DAYS) - 1
    downside = np.sqrt(np.mean(np.minimum(0, r - rf_d) ** 2)) * np.sqrt(TRADING_DAYS)
    peak = values.cummax()
    mdd = float((values / peak - 1).min())
    st = Stats(ret=ret, sd=sd, downside=downside,
               sharpe=(ret - rf) / sd if sd else np.nan,
               sortino=(ret - rf) / downside if downside else np.nan, mdd=mdd)
    if bench is not None:
        b = bench.pct_change().to_numpy()[1:]
        cov = np.cov(r, b, ddof=1)
        st.beta = cov[0, 1] / cov[1, 1] if cov[1, 1] else np.nan
        st.corr = float(np.corrcoef(r, b)[0, 1])
        st.r2 = st.corr ** 2
        bret = (bench.iloc[-1] / bench.iloc[0]) ** (1 / yrs) - 1
        st.alpha = ret - (rf + st.beta * (bret - rf))
        st.te = (r - b).std(ddof=1) * np.sqrt(TRADING_DAYS)
        st.up = _capture(r, b, b > 0)
        st.down = _capture(r, b, b < 0)
    return st


def align(series: dict[str, pd.Series]) -> pd.DataFrame:
    """Align several value series on common dates (carrying gaps forward)."""
    df = pd.concat(series, axis=1).sort_index().ffill()
    return df.dropna()


def portfolio_values(prices: pd.DataFrame, weights: dict[str, float], rebalance: str = "daily") -> pd.Series:
    """Value of a portfolio starting at 1.0.

    rebalance="daily" keeps weights constant (the model as specified);
    rebalance="none" is buy-and-hold from the start weights.
    """
    w = pd.Series(weights, dtype=float)
    w = w[w.index.isin(prices.columns)]
    if w.sum() <= 0:
        raise ValueError("weights must be positive")
    w = w / w.sum()
    px = prices[w.index]
    if rebalance == "none":
        return (px / px.iloc[0] * w).sum(axis=1)
    rets = px.pct_change().fillna(0.0) @ w
    return (1 + rets).cumprod()


def portfolio_risk(prices: pd.DataFrame, weights: dict[str, float]) -> dict:
    """Ex-post volatility decomposition from the covariance matrix.

    Returns annualised portfolio std dev, each holding's share of total risk,
    and the diversification ratio (weighted-average std dev / portfolio std dev).
    """
    w = pd.Series(weights, dtype=float)
    w = w[w.index.isin(prices.columns)]
    w = w / w.sum()
    r = prices[w.index].pct_change().dropna()
    cov = r.cov().to_numpy() * TRADING_DAYS
    wv = w.to_numpy()
    var = float(wv @ cov @ wv)
    sd = np.sqrt(var)
    contrib = wv * (cov @ wv) / var if var else np.zeros_like(wv)
    indiv = np.sqrt(np.diag(cov))
    return {
        "sd": sd,
        "risk_share": dict(zip(w.index, contrib.round(6).tolist())),
        "diversification_ratio": float(wv @ indiv / sd) if sd else None,
    }


def correlation(prices: pd.DataFrame) -> pd.DataFrame:
    return prices.pct_change().dropna().corr()


def trailing_returns(values: pd.Series) -> dict[str, float | None]:
    """Point-to-point returns: absolute under 1 year, annualised from 1 year up."""
    values = values.dropna().sort_index()
    out: dict[str, float | None] = {}
    for label, months in (("1m", 1), ("3m", 3), ("6m", 6), ("1y", 12), ("3y", 36), ("5y", 60), ("10y", 120)):
        s = window_slice(values, months / 12)
        if s.empty:
            out[label] = None
            continue
        g = s.iloc[-1] / s.iloc[0]
        out[label] = float(g ** (12 / months) - 1) if months >= 12 else float(g - 1)
    return out


def rolling_returns(values: pd.Series, years: int = 3) -> pd.Series:
    """Annualised rolling returns, one per trading day, for consistency charts."""
    values = values.dropna().sort_index()
    shifted = values.copy()
    shifted.index = shifted.index + pd.DateOffset(years=years)
    base = shifted.reindex(values.index, method="ffill")
    return ((values / base) ** (1 / years) - 1).dropna()
