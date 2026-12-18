"""Database schema: everything is security x metric x date.

SQLite for development, Postgres (with TimescaleDB for `prices`) in production.
Only SQLAlchemy Core is used so the same code runs on both.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import (
    Column, Date, Float, ForeignKey, Integer, MetaData, String, Table,
    UniqueConstraint, create_engine, select,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Engine

from . import config

metadata = MetaData()

securities = Table(
    "securities", metadata,
    Column("id", Integer, primary_key=True),
    Column("kind", String(16), nullable=False),          # fund | stock | index
    Column("code", String(32), nullable=False),          # AMFI scheme code or NSE symbol
    Column("isin", String(16)),
    Column("isin_reinvest", String(16)),
    Column("name", String(255), nullable=False),
    Column("amc", String(128)),
    Column("scheme_type", String(64)),                   # Open Ended Schemes, ...
    Column("category", String(128)),                     # Equity - Large Cap Fund (normalised, see amfi.normalize_category)
    Column("plan", String(16)),                          # Direct | Regular
    Column("option", String(16)),                        # Growth | IDCW
    UniqueConstraint("kind", "code", name="uq_security_kind_code"),
)

prices = Table(
    "prices", metadata,
    Column("security_id", Integer, ForeignKey("securities.id"), primary_key=True),
    Column("date", Date, primary_key=True),
    Column("value", Float, nullable=False),              # close price or NAV
)

metrics = Table(
    "metrics", metadata,
    Column("security_id", Integer, ForeignKey("securities.id"), primary_key=True),
    Column("metric", String(32), primary_key=True),      # ret, sd, sharpe, ...
    Column("window", String(8), primary_key=True),       # 1y, 3y, 5y
    Column("asof", Date, nullable=False),
    Column("value", Float),
)


# The funds Kosh tracks in depth: chosen by `jobs.select_universe`, refreshed on demand.
universe = Table(
    "universe", metadata,
    Column("security_id", Integer, ForeignKey("securities.id"), primary_key=True),
    Column("rank", Integer, nullable=False),             # 1 = best in its category
    Column("category", String(128)),
    Column("score", Float),                              # risk-adjusted return used to rank
    Column("basis", String(16)),                         # e.g. sharpe_3y
    Column("asof", Date, nullable=False),
)


def get_engine(url: str | None = None) -> Engine:
    engine = create_engine(url or config.DB_URL, future=True)
    metadata.create_all(engine)
    return engine


def _insert(engine: Engine, table: Table):
    return (pg_insert if engine.dialect.name == "postgresql" else sqlite_insert)(table)


def upsert_security(conn, engine: Engine, row: dict) -> int:
    """Insert or update a security by (kind, code); return its id."""
    stmt = _insert(engine, securities).values(**row)
    updatable = {k: stmt.excluded[k] for k in row if k not in ("kind", "code") and row[k] is not None}
    stmt = stmt.on_conflict_do_update(index_elements=["kind", "code"], set_=updatable) if updatable \
        else stmt.on_conflict_do_nothing(index_elements=["kind", "code"])
    conn.execute(stmt)
    return conn.execute(
        select(securities.c.id).where(securities.c.kind == row["kind"], securities.c.code == row["code"])
    ).scalar_one()


def upsert_prices(conn, engine: Engine, security_id: int, points: list[tuple[date, float]]) -> int:
    if not points:
        return 0
    rows = [{"security_id": security_id, "date": d, "value": v} for d, v in points]
    for i in range(0, len(rows), 2000):
        stmt = _insert(engine, prices).values(rows[i:i + 2000])
        stmt = stmt.on_conflict_do_update(
            index_elements=["security_id", "date"], set_={"value": stmt.excluded.value})
        conn.execute(stmt)
    return len(rows)


def upsert_metrics(conn, engine: Engine, rows: list[dict]) -> None:
    if not rows:
        return
    stmt = _insert(engine, metrics).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["security_id", "metric", "window"],
        set_={"asof": stmt.excluded.asof, "value": stmt.excluded.value})
    conn.execute(stmt)
