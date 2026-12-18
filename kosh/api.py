"""HTTP API for the Kosh web app."""
from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select

from . import config, db
from .jobs import price_series, security_id
from .metrics import (align, correlation, portfolio_risk, portfolio_values, series_stats,
                      trailing_returns, window_slice)

engine = db.get_engine(os.environ.get("KOSH_DB_URL", config.DB_URL))
app = FastAPI(title="Kosh API", version="0.1.0")

SORTABLE = {"ret", "sd", "downside", "sharpe", "sortino", "mdd", "beta", "alpha", "corr", "r2", "te", "up", "down"}
WINDOW_YEARS = config.WINDOWS


def _window(w: str) -> float:
    if w not in WINDOW_YEARS:
        raise HTTPException(400, f"window must be one of {sorted(WINDOW_YEARS)}")
    return WINDOW_YEARS[w]


def _fund_row(r) -> dict:
    return {k: r._mapping[k] for k in ("code", "name", "amc", "category", "plan", "option", "isin")}


@app.get("/api/health")
def health():
    with engine.connect() as c:
        n = c.execute(select(func.count()).select_from(db.securities)).scalar_one()
    return {"ok": True, "securities": n}


@app.get("/api/categories")
def categories():
    s = db.securities
    with engine.connect() as c:
        rows = c.execute(select(s.c.category, func.count()).where(s.c.kind == "fund")
                         .group_by(s.c.category).order_by(s.c.category)).all()
    return [{"category": cat, "count": n} for cat, n in rows if cat]


@app.get("/api/funds")
def funds(category: str | None = None, plan: str | None = "Direct", option: str | None = "Growth",
          q: str | None = None, window: str = "3y", sort: str = "sharpe", order: str = "desc",
          limit: int = Query(50, le=500), offset: int = 0):
    """Fund screener: schemes with their latest NAV and precomputed metrics."""
    return _screen("fund", category, plan, option, q, window, sort, order, limit, offset)


@app.get("/api/stocks")
def stocks(q: str | None = None, window: str = "1y", sort: str = "tr_1y", order: str = "desc",
           limit: int = Query(50, le=500), offset: int = 0):
    """Stock screener: NSE equities (and BSE-only ones) with risk and return metrics."""
    return _screen("stock", None, None, None, q, window, sort, order, limit, offset)


@app.get("/api/indices")
def indices(q: str | None = None, window: str = "1y", sort: str = "tr_1y", order: str = "desc",
            limit: int = Query(100, le=500), offset: int = 0):
    return _screen("index", None, None, None, q, window, sort, order, limit, offset)


@app.get("/api/{kind}/{code}/prices")
def prices(kind: str, code: str, years: float = 1, every: int = Query(1, ge=1, le=20)):
    """Closing prices for a stock or index (kind = stocks | indices)."""
    k = {"stocks": "stock", "indices": "index"}.get(kind)
    if not k:
        raise HTTPException(404, "kind must be stocks or indices")
    with engine.connect() as c:
        sid = security_id(c, code, k)
        if sid is None:
            raise HTTPException(404, f"no {k} {code}")
        s = price_series(c, sid)
    s = window_slice(s, years) if years and len(s) else s
    return [[d.date().isoformat(), round(float(v), 4)] for d, v in s.iloc[::every].items()]


def _screen(kind, category, plan, option, q, window, sort, order, limit, offset):
    _window(window)
    if sort not in SORTABLE and not sort.startswith("tr_"):
        raise HTTPException(400, f"cannot sort by {sort}")
    s, m, p = db.securities, db.metrics, db.prices
    conds = [s.c.kind == kind]
    if category:
        conds.append(s.c.category == category)
    if plan:
        conds.append(s.c.plan == plan)
    if option:
        conds.append(s.c.option == option)
    if q:
        like = f"%{q}%"
        conds.append(or_(s.c.name.ilike(like), s.c.amc.ilike(like), s.c.code.ilike(like)))
    sort_m = m.alias("sort_m")
    sort_window = "pt" if sort.startswith("tr_") else window
    col = sort_m.c.value
    stmt = (select(s, col.label("sortval"))
            .select_from(s.outerjoin(sort_m, and_(sort_m.c.security_id == s.c.id,
                                                   sort_m.c.metric == sort, sort_m.c.window == sort_window)))
            .where(*conds)
            .order_by(col.is_(None), col.desc() if order == "desc" else col.asc())
            .limit(limit).offset(offset))
    with engine.connect() as c:
        total = c.execute(select(func.count()).select_from(s).where(*conds)).scalar_one()
        rows = c.execute(stmt).all()
        ids = [r.id for r in rows]
        mets = c.execute(select(m).where(m.c.security_id.in_(ids), m.c.window.in_([window, "pt"]))).all()
        latest = (select(p.c.security_id, func.max(p.c.date).label("d"))
                  .where(p.c.security_id.in_(ids)).group_by(p.c.security_id).subquery())
        last = c.execute(select(p.c.security_id, p.c.date, p.c.value).join(
            latest, and_(latest.c.security_id == p.c.security_id, latest.c.d == p.c.date))).all() if ids else []
    by_id: dict[int, dict] = {i: {} for i in ids}
    asof: dict[int, str] = {}
    for mm in mets:
        by_id[mm.security_id][mm.metric] = mm.value
        asof[mm.security_id] = mm.asof.isoformat()
    navs = {x.security_id: (x.date.isoformat(), x.value) for x in last}
    return {
        "total": total, "window": window,
        "rows": [{**_fund_row(r), "nav": navs.get(r.id, (None, None))[1], "nav_date": navs.get(r.id, (None, None))[0],
                  "metrics_asof": asof.get(r.id), "metrics": by_id.get(r.id, {})} for r in rows],
    }


def _fund(c, code: str):
    r = c.execute(select(db.securities).where(db.securities.c.kind == "fund", db.securities.c.code == code)).first()
    if not r:
        raise HTTPException(404, f"no fund with scheme code {code}")
    return r


@app.get("/api/funds/{code}")
def fund_detail(code: str):
    with engine.connect() as c:
        r = _fund(c, code)
        s = price_series(c, r.id)
        mets = c.execute(select(db.metrics).where(db.metrics.c.security_id == r.id)).all()
    out: dict[str, dict] = {}
    for mm in mets:
        out.setdefault(mm.window, {})[mm.metric] = mm.value
    return {**_fund_row(r), "nav": float(s.iloc[-1]) if len(s) else None,
            "nav_date": s.index[-1].date().isoformat() if len(s) else None,
            "history_start": s.index[0].date().isoformat() if len(s) else None,
            "trailing": trailing_returns(s) if len(s) else {}, "metrics": out}


@app.get("/api/funds/{code}/nav")
def fund_nav(code: str, years: float = 3, every: int = Query(1, ge=1, le=20)):
    with engine.connect() as c:
        s = price_series(c, _fund(c, code).id)
    s = window_slice(s, years) if years else s
    if s.empty:
        return []
    pts = s.iloc[::every]
    if pts.index[-1] != s.index[-1]:
        pts = pd.concat([pts, s.iloc[-1:]])
    return [[d.date().isoformat(), round(float(v), 4)] for d, v in pts.items()]


def _load(codes: list[str], years: float, benchmark: str) -> tuple[pd.DataFrame, pd.Series]:
    with engine.connect() as c:
        series = {}
        for code in codes:
            sid = security_id(c, code)
            if sid is None:
                raise HTTPException(404, f"no fund with scheme code {code}")
            series[code] = price_series(c, sid)
        bid = security_id(c, benchmark)
        if bid is None:
            raise HTTPException(404, f"benchmark {benchmark} not loaded")
        bench = price_series(c, bid)
    df = align({**series, "__bench__": bench})
    df = df[df.index >= df.index[-1] - pd.DateOffset(months=round(years * 12))]
    if len(df) < 20:
        raise HTTPException(422, "not enough common history for this window")
    return df.drop(columns="__bench__"), df["__bench__"]


@app.get("/api/compare")
def compare(codes: str, window: str = "3y", rf: float = config.RISK_FREE, benchmark: str = config.DEFAULT_BENCHMARK):
    """Side-by-side statistics on common dates, plus the correlation matrix."""
    years = _window(window)
    cl = [c for c in dict.fromkeys(codes.split(",")) if c]
    if not 1 <= len(cl) <= 20:
        raise HTTPException(400, "give 1 to 20 scheme codes")
    px, bench = _load(cl, years, benchmark)
    stats = {c: series_stats(px[c], bench, rf=rf).as_dict() for c in cl}
    corr = correlation(px)
    return {"window": window, "start": px.index[0].date().isoformat(), "end": px.index[-1].date().isoformat(),
            "benchmark": {"code": benchmark, **series_stats(bench, bench, rf=rf).as_dict()},
            "stats": stats, "correlation": {"codes": cl, "matrix": corr.round(4).values.tolist()}}


class Holding(BaseModel):
    code: str
    weight: float = Field(gt=0)


class PortfolioRequest(BaseModel):
    holdings: list[Holding] = Field(min_length=1, max_length=50)
    window: str = "3y"
    rf: float = config.RISK_FREE
    benchmark: str = config.DEFAULT_BENCHMARK
    rebalance: str = "daily"
    amount: float = 1_000_000


@app.post("/api/portfolio")
def portfolio(req: PortfolioRequest):
    """Risk and return of a model portfolio against the benchmark."""
    years = _window(req.window)
    weights: dict[str, float] = {}
    for h in req.holdings:
        weights[h.code] = weights.get(h.code, 0) + h.weight
    px, bench = _load(list(weights), years, req.benchmark)
    total = sum(weights.values())
    weights = {k: v / total for k, v in weights.items()}
    val = portfolio_values(px, weights, rebalance=req.rebalance)
    st = series_stats(val, bench, rf=req.rf).as_dict()
    risk = portfolio_risk(px, weights)
    bnorm = bench / bench.iloc[0]
    step = max(1, len(val) // 260)
    growth = [[d.date().isoformat(), round(float(v) * req.amount, 2), round(float(b) * req.amount, 2)]
              for (d, v), b in zip(val.iloc[::step].items(), bnorm.iloc[::step])]
    return {"window": req.window, "start": px.index[0].date().isoformat(), "end": px.index[-1].date().isoformat(),
            "weights": weights, "stats": st, "benchmark": series_stats(bench, bench, rf=req.rf).as_dict(),
            "risk": risk, "growth": growth,
            "final_value": float(val.iloc[-1] * req.amount), "benchmark_final": float(bnorm.iloc[-1] * req.amount)}


WEB = Path(__file__).resolve().parent.parent / "web"
if WEB.exists():
    # Mounted last so every /api route above takes precedence.
    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
