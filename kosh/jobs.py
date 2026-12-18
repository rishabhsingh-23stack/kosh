"""Nightly jobs: load data, then compute every metric for every security."""
from __future__ import annotations

import logging

import pandas as pd
from sqlalchemy import select
from sqlalchemy.engine import Engine

from . import config, db
from .ingest import amfi, exchange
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


def load_bhavcopy(engine: Engine, text: str, exch: str) -> int:
    """Upsert equities and closing prices from an NSE or BSE UDiFF bhavcopy.

    NSE is the primary listing. A BSE row whose ISIN is already known from NSE
    is skipped; BSE-only companies are stored with code "BSE:<scrip code>".
    """
    bars = exchange.parse_udiff(text, exch)
    n = 0
    with engine.begin() as conn:
        known = {}
        if exch.upper() == "BSE":
            known = dict(conn.execute(select(db.securities.c.isin, db.securities.c.code)
                                      .where(db.securities.c.kind == "stock")).all())
        for b in bars:
            if exch.upper() == "BSE" and b.isin in known and not known[b.isin].startswith("BSE:"):
                continue
            code = b.symbol if exch.upper() == "NSE" else f"BSE:{b.symbol}"
            sid = db.upsert_security(conn, engine, {
                "kind": "stock", "code": code, "isin": b.isin, "name": b.name or b.ticker,
                "category": None, "plan": None, "option": None})
            db.upsert_prices(conn, engine, sid, [(b.date, b.close)])
            n += 1
    log.info("%s bhavcopy: %d equities", exch, n)
    return n


def load_indices(engine: Engine, text: str) -> int:
    rows = exchange.parse_index_close(text)
    with engine.begin() as conn:
        for r in rows:
            sid = db.upsert_security(conn, engine, {"kind": "index", "code": r.name, "name": r.name})
            db.upsert_prices(conn, engine, sid, [(r.date, r.close)])
    log.info("indices: %d", len(rows))
    return len(rows)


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


INDEX_BENCHMARK = "Nifty 50"


def compute_all(engine: Engine, rf: float = config.RISK_FREE, benchmark: str = config.DEFAULT_BENCHMARK) -> int:
    """Compute windowed risk metrics and trailing returns for every security.

    Funds are measured against the fund benchmark (a Nifty 50 index fund until
    licensed TRI data is loaded); stocks and indices against the Nifty 50 index.
    """
    out: list[dict] = []
    with engine.connect() as conn:
        for kind, bcode, bkind in (("fund", benchmark, "fund"), ("stock", INDEX_BENCHMARK, "index"),
                                   ("index", INDEX_BENCHMARK, "index")):
            bid = security_id(conn, bcode, bkind)
            bench = price_series(conn, bid) if bid else None
            ids = conn.execute(select(db.securities.c.id).where(db.securities.c.kind == kind)).scalars().all()
            for sid in ids:
                s = price_series(conn, sid)
                if len(s) < 20:
                    continue
                asof = s.index[-1].date()
                for label, years in config.WINDOWS.items():
                    w = window_slice(s, years)
                    if w.empty:
                        continue
                    st = series_stats(w, bench if bench is not None and len(bench) else None, rf=rf)
                    if st is None:
                        continue
                    for k, v in st.as_dict().items():
                        out.append({"security_id": sid, "metric": k, "window": label, "asof": asof, "value": v})
                for label, v in trailing_returns(s).items():
                    out.append({"security_id": sid, "metric": f"tr_{label}", "window": "pt", "asof": asof, "value": v})
    with engine.begin() as conn:
        for i in range(0, len(out), 2000):
            db.upsert_metrics(conn, engine, out[i:i + 2000])
    log.info("metrics: %d values", len(out))
    return len(out)
