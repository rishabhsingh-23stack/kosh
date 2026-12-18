"""Nightly jobs: load data, then compute every metric for every security."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from . import config, db
from .ingest import amfi, exchange
from .metrics import series_stats, trailing_returns, window_slice

log = logging.getLogger("kosh.jobs")


def load_navall(engine: Engine, text: str) -> int:
    """Upsert every scheme and its latest NAV from AMFI's NAVAll.txt."""
    rows = amfi.parse_navall(text)
    tracked = tracked_codes(engine)
    with engine.begin() as conn:
        for s in rows:
            sid = db.upsert_security(conn, engine, {
                "kind": "fund", "code": s.code, "isin": s.isin, "isin_reinvest": s.isin_reinvest,
                "name": s.name, "amc": s.amc, "scheme_type": s.scheme_type,
                "category": s.category, "plan": s.plan, "option": s.option})
            if tracked is None or s.code in tracked:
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


def tracked_codes(engine: Engine) -> set[str] | None:
    """Fund codes in the universe plus the benchmark, or None before a universe is chosen."""
    with engine.connect() as conn:
        codes = set(conn.execute(select(db.securities.c.code).join(
            db.universe, db.universe.c.security_id == db.securities.c.id)).scalars())
    return (codes | {config.DEFAULT_BENCHMARK}) if codes else None


def backfill_candidates(engine: Engine, all_plans: bool = False, min_points: int = 30) -> list[str]:
    """Open-ended fund codes that still need their NAV history downloaded.

    By default only Direct Growth plans, which is what advisors compare. A fund
    counts as done once it has more than `min_points` NAVs stored, so the job
    can be stopped and re-run and only picks up what is missing.
    """
    s, p = db.securities, db.prices
    counts = select(p.c.security_id, func.count().label("n")).group_by(p.c.security_id).subquery()
    q = (select(s.c.code).select_from(s.outerjoin(counts, counts.c.security_id == s.c.id))
         .where(s.c.kind == "fund", func.coalesce(counts.c.n, 0) <= min_points,
                s.c.scheme_type.like("Open Ended%")))
    if not all_plans:
        q = q.where(s.c.plan == "Direct", s.c.option == "Growth")
    tracked = tracked_codes(engine)
    if tracked is not None:
        q = q.where(s.c.code.in_(tracked))
    with engine.connect() as conn:
        return sorted(conn.execute(q).scalars().all(), key=int)


def _retry(fn: Callable[[], dict], tries: int = 3, wait: float = 2.0) -> dict:
    for i in range(tries):
        try:
            return fn()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(wait * (i + 1))
    raise AssertionError("unreachable")


def backfill_funds(engine: Engine, codes: Iterable[str], fetch: Callable[[str], dict] | None = None,
                   workers: int = 8, progress_every: int = 100) -> dict[str, int]:
    """Download and store the full NAV history of each scheme code.

    Downloads run in parallel; database writes stay on this thread. A scheme
    that keeps failing is logged and skipped so one bad code never stops the run.
    """
    fetch = fetch or amfi.fetch_history
    codes = list(codes)
    done: dict[str, int] = {}
    failed: list[str] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_retry, lambda c=c: fetch(c)): c for c in codes}
        for i, fut in enumerate(as_completed(futures), 1):
            code = futures[fut]
            try:
                payload = fut.result()
                if not payload.get("data"):
                    raise ValueError("no NAV history")
                _, done[code] = load_history(engine, payload)
            except Exception as e:  # noqa: BLE001 - keep going, report at the end
                failed.append(code)
                log.warning("%s: %s", code, e)
            if i % progress_every == 0:
                log.info("backfill: %d/%d", i, len(codes))
    log.info("backfill: %d loaded, %d failed%s", len(done), len(failed),
             f" ({', '.join(failed[:20])})" if failed else "")
    return done


# Categories that are cash parking or wrappers rather than advisory building blocks.
_SKIP_CATEGORIES = ("overnight", "liquid", "fund of funds", "fof", "etf")


def select_universe(engine: Engine, n: int = config.UNIVERSE_SIZE, prune: bool = True) -> int:
    """Choose the best `n` Direct Growth funds and keep data only for them.

    "Best" means highest 3-year Sharpe ratio (risk-adjusted return), so every
    fund chosen has at least three years of track record. Seats are shared out
    across categories in proportion to how many eligible funds each has (at
    least one each), so the list covers large cap, mid cap, debt, hybrid and so
    on rather than only the hottest category. Funds not chosen keep their name
    and category but lose their price history and metrics.
    """
    s, m = db.securities, db.metrics
    with engine.connect() as conn:
        rows = conn.execute(
            select(s.c.id, s.c.category, m.c.value, m.c.asof)
            .join(m, m.c.security_id == s.c.id)
            .where(s.c.kind == "fund", s.c.plan == "Direct", s.c.option == "Growth",
                   s.c.scheme_type.like("Open Ended%"), m.c.metric == "sharpe", m.c.window == "3y",
                   m.c.value.is_not(None))
        ).all()
        bench_id = security_id(conn, config.DEFAULT_BENCHMARK)
    if not rows:
        log.warning("universe: no fund has 3 years of history yet")
        return 0
    newest = max(r.asof for r in rows)
    rows = [r for r in rows if (newest - r.asof).days <= 10  # still publishing NAVs
            and not any(k in (r.category or "").lower() for k in _SKIP_CATEGORIES)]
    by_cat: dict[str, list] = {}
    for r in rows:
        by_cat.setdefault(r.category or "Other", []).append(r)
    for lst in by_cat.values():
        lst.sort(key=lambda r: r.value, reverse=True)
    n = min(n, len(rows))
    # Largest-remainder share of seats, minimum one per category.
    seats = {c: 1 for c in by_cat}
    spare = n - len(seats)
    if spare < 0:  # more categories than seats: best category leaders win
        leaders = sorted(by_cat, key=lambda c: by_cat[c][0].value, reverse=True)[:n]
        seats = {c: 1 for c in leaders}
    else:
        total = sum(len(v) - 1 for v in by_cat.values()) or 1
        quota = {c: spare * (len(v) - 1) / total for c, v in by_cat.items()}
        for c in by_cat:
            seats[c] += int(quota[c])
        left = n - sum(seats.values())
        for c in sorted(by_cat, key=lambda c: quota[c] - int(quota[c]), reverse=True)[:left]:
            seats[c] += 1
    chosen = [r for c, k in seats.items() for r in by_cat[c][:k]]
    chosen.sort(key=lambda r: r.value, reverse=True)
    asof = date.today()
    with engine.begin() as conn:
        conn.execute(db.universe.delete())
        conn.execute(db.universe.insert(), [
            {"security_id": r.id, "rank": i, "category": r.category, "score": r.value,
             "basis": "sharpe_3y", "asof": asof} for i, r in enumerate(chosen, 1)])
        if prune:
            keep = select(db.universe.c.security_id)
            drop = select(s.c.id).where(s.c.kind == "fund", s.c.id.not_in(keep), s.c.id != (bench_id or -1))
            for t in (db.prices, db.metrics):
                conn.execute(t.delete().where(t.c.security_id.in_(drop)))
    if prune and engine.dialect.name == "sqlite":
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql("VACUUM")
    log.info("universe: %d funds across %d categories", len(chosen), len(seats))
    return len(chosen)


def load_exchange_day(engine: Engine, d: date, client=None, bse: bool = True) -> list[str]:
    """Load one trading day of NSE (and BSE) bhavcopy plus NSE index closes."""
    client = client or exchange._client()
    nse = exchange.fetch_nse_bhavcopy(d, client)
    if nse is None:
        return []
    msg = [f"NSE {load_bhavcopy(engine, nse, 'NSE')}"]
    if bse and (b := exchange.fetch_bse_bhavcopy(d, client)):
        msg.append(f"BSE {load_bhavcopy(engine, b, 'BSE')}")
    if idx := exchange.fetch_nse_indices(d, client):
        msg.append(f"indices {load_indices(engine, idx)}")
    return msg


def nightly(engine: Engine, days_back: int = 5, exchanges: bool = True,
            rebuild_universe: bool = False) -> dict[str, object]:
    """The scheduled job: today's NAVs, history for any new fund, exchange data, metrics.

    Each step is independent: if the exchange sites refuse the download, fund
    data and metrics still update.
    """
    report: dict[str, object] = {}
    report["navall"] = load_navall(engine, amfi.fetch_navall())
    report["backfilled"] = len(backfill_funds(engine, backfill_candidates(engine)))
    if tracked_codes(engine) is None or rebuild_universe:
        compute_all(engine, kinds=("fund",))
        report["universe"] = select_universe(engine)
    if exchanges:
        try:
            client = exchange._client()
            today = date.today()
            for k in range(days_back, -1, -1):
                d = today - timedelta(days=k)
                if d.weekday() < 5 and (msg := load_exchange_day(engine, d, client)):
                    report[f"exchange {d}"] = ", ".join(msg)
        except Exception as e:  # noqa: BLE001
            log.warning("exchange download failed: %s", e)
            report["exchange"] = f"failed: {e}"
    report["metrics"] = compute_all(engine)
    return report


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


def compute_all(engine: Engine, rf: float = config.RISK_FREE, benchmark: str = config.DEFAULT_BENCHMARK,
                kinds: tuple[str, ...] = ("fund", "stock", "index")) -> int:
    """Compute windowed risk metrics and trailing returns for every security.

    Funds are measured against the fund benchmark (a Nifty 50 index fund until
    licensed TRI data is loaded); stocks and indices against the Nifty 50 index.
    """
    out: list[dict] = []
    with engine.connect() as conn:
        for kind, bcode, bkind in (("fund", benchmark, "fund"), ("stock", INDEX_BENCHMARK, "index"),
                                   ("index", INDEX_BENCHMARK, "index")):
            if kind not in kinds:
                continue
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
                    try:
                        st = series_stats(w, bench if bench is not None and len(bench) else None, rf=rf)
                    except Exception as e:  # noqa: BLE001 - one bad series must not stop the run
                        log.warning("metrics %s %s: %s", sid, label, e)
                        continue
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
