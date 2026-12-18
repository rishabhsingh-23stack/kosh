"""Nightly jobs: load data, then compute every metric for every security."""
from __future__ import annotations

import logging

import pandas as pd
from sqlalchemy import select
from sqlalchemy.engine import Engine

from . import config, db
from .ingest import amfi
from .metrics import series_stats, trailing_returns, window_slice

log = logging.getLogger("kosh.jobs")


def load_navall(engine: Engine, text: str) -> int:
    """Upsert every scheme and its latest NAV from AMFI's NAVAll.txt."""
    rows = amfi.parse_navall(text)
    with engine.begin() as conn:
        for s in rows:
            sid = db.upsert_security(conn, engine, {
                "kind": "fund", "code": s.code, "isin": s.isin, "isin_reinvest": s.isin_reinvest,
                "name": s.name, "amc": s.amc, "scheme_type": s.scheme_type,
                "category": s.category, "plan": s.plan, "option": s.option})
            db.upsert_prices(conn, engine, sid, [(s.date, s.nav)])
    log.info("NAVAll: %d schemes", len(rows))
    return len(rows)


def load_history(engine: Engine, payload: dict) -> tuple[int, int]:
    """Upsert one scheme and its full NAV history from an mfapi.in payload."""
    row, pts = amfi.parse_mfapi(payload)
    with engine.begin() as conn:
        sid = db.upsert_security(conn, engine, row)
        n = db.upsert_prices(conn, engine, sid, pts)
    return sid, n


def price_series(conn, security_id: int) -> pd.Series:
    rows = conn.execute(
        select(db.prices.c.date, db.prices.c.value)
        .where(db.prices.c.security_id == security_id).order_by(db.prices.c.date)
    ).all()
    if not rows:
        return pd.Series(dtype=float)
    return pd.Series([v for _, v in rows], index=pd.to_datetime([d for d, _ in rows]), dtype=float)


def security_id(conn, code: str, kind: str = "fund") -> int | None:
    return conn.execute(
        select(db.securities.c.id).where(db.securities.c.kind == kind, db.securities.c.code == code)
    ).scalar_one_or_none()


def compute_all(engine: Engine, rf: float = config.RISK_FREE, benchmark: str = config.DEFAULT_BENCHMARK) -> int:
    """Compute windowed risk metrics and trailing returns for every fund."""
    with engine.connect() as conn:
        bid = security_id(conn, benchmark)
        bench = price_series(conn, bid) if bid else None
        ids = conn.execute(select(db.securities.c.id).where(db.securities.c.kind == "fund")).scalars().all()
        out: list[dict] = []
        for sid in ids:
            s = price_series(conn, sid)
            if len(s) < 20:
                continue
            asof = s.index[-1].date()
            for label, years in config.WINDOWS.items():
                w = window_slice(s, years)
                if w.empty:
                    continue
                b = bench if bench is not None and len(bench) else None
                st = series_stats(w, b, rf=rf)
                if st is None:
                    continue
                for k, v in st.as_dict().items():
                    out.append({"security_id": sid, "metric": k, "window": label, "asof": asof, "value": v})
            for label, v in trailing_returns(s).items():
                out.append({"security_id": sid, "metric": f"tr_{label}", "window": "pt", "asof": asof, "value": v})
    with engine.begin() as conn:
        for i in range(0, len(out), 2000):
            db.upsert_metrics(conn, engine, out[i:i + 2000])
    log.info("metrics: %d values for %d funds", len(out), len(ids))
    return len(out)
