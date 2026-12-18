"""Build the static website (web/index.html + a fresh data.json) from the database.

The nightly job runs this after updating the data, so the public site always
shows last night's numbers without needing a server. Market commentary, rates,
the calendar and stock fundamentals come from web/data.json (edited by hand);
fund NAVs and metrics, and stock and index prices, come from the database.
"""
from __future__ import annotations

import json
import math
import shutil
import statistics
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import Engine

from . import config, db

WEB = Path(__file__).resolve().parent.parent / "web"

# Dashboard symbol -> (kind, code in the database)
INDEX_CODES = {"^NSEI": "Nifty 50", "^BSESN": "S&P BSE SENSEX", "^NSEBANK": "Nifty Bank", "^CNXIT": "Nifty IT"}


def _points(conn, sid: int, since: date | None = None) -> list[tuple[date, float]]:
    q = select(db.prices.c.date, db.prices.c.value).where(
        db.prices.c.security_id == sid, db.prices.c.value > 0).order_by(db.prices.c.date)
    if since:
        q = q.where(db.prices.c.date >= since)
    return [(d, v) for d, v in conn.execute(q).all()]


def _short_name(name: str) -> str:
    for sep in (" - Direct", "- Direct", " Direct Plan"):
        name = name.split(sep)[0]
    return name.strip()


def fund_rows(conn) -> tuple[list[dict], dict]:
    s, u = db.securities, db.universe
    rows = conn.execute(
        select(s.c.id, s.c.code, s.c.name, s.c.amc, s.c.category, u.c.rank)
        .select_from(s.outerjoin(u, u.c.security_id == s.c.id))
        .where(s.c.kind == "fund", (u.c.security_id.is_not(None)) | (s.c.code == config.DEFAULT_BENCHMARK))
        .order_by(s.c.category, u.c.rank)).all()
    funds, navmap, seen = [], {}, set()
    for sid, code, name, amc, cat, rank in rows:
        pts = _points(conn, sid)
        if len(pts) < 300:
            continue
        last_d, last = pts[-1]
        navmap[code] = dict(pts)

        def at(y: int):
            t = last_d.replace(year=last_d.year - y)
            older = [v for d, v in pts if d <= t]
            return older[-1] if older else None

        def cagr(y: int):
            a = at(y)
            return round(((last / a) ** (1 / y) - 1) * 100, 1) if a else None

        yr = [p for p in pts if p[0] > last_d - timedelta(days=366)]
        lr = [math.log(yr[i][1] / yr[i - 1][1]) for i in range(1, len(yr))]
        peak = mdd = 0.0
        for d, v in pts:
            if d > last_d - timedelta(days=3 * 366):
                peak = max(peak, v)
                mdd = min(mdd, v / peak - 1)
        weekly = yr[::5] + ([yr[-1]] if yr[-1] not in yr[::5] else [])
        short = _short_name(name)
        if short in seen:
            short += f" ({code})"
        seen.add(short)
        funds.append({
            "name": short, "amc": (amc or "").replace(" Mutual Fund", ""), "category": cat, "rank": rank,
            "code": int(code), "nav": round(last, 2), "navDate": last_d.isoformat(),
            "r1y": cagr(1), "r3y": cagr(3), "r5y": cagr(5),
            "vol": round(statistics.pstdev(lr) * math.sqrt(250) * 100, 1), "mdd": round(mdd * 100, 1),
            "risk": None, "spark": [round(v, 3) for _, v in weekly]})
    # One shared 3-year date axis (the benchmark's trading days).
    bench = navmap.get(config.DEFAULT_BENCHMARK) or max(navmap.values(), key=len)
    end = max(bench)
    start = end - timedelta(days=int(3 * 365.25) + 3)
    dates = sorted(d for d in bench if start <= d <= end)
    nav = {"dates": [d.isoformat() for d in dates], "v": {}}
    for code, m in navmap.items():
        before = [v for d, v in sorted(m.items()) if d < start]
        last = before[-1] if before else None
        arr = []
        for d in dates:
            last = m.get(d, last)
            arr.append(None if last is None else float(f"{last:.5g}"))
        first = next(v for v in arr if v is not None)
        nav["v"][code] = [first if v is None else v for v in arr]  # funds a few days short of 3 years
    return funds, nav


def refresh_series(conn, series: dict) -> date | None:
    """Replace each dashboard stock/index price history with the last year from the database."""
    latest = None
    for sym, item in series.items():
        kind = "index" if item.get("kind") == "index" else "stock"
        code = INDEX_CODES.get(sym) if kind == "index" else item.get("short")
        sid = conn.execute(select(db.securities.c.id).where(
            db.securities.c.kind == kind, db.securities.c.code == code)).scalar_one_or_none() if code else None
        if sid is None:
            continue
        pts = _points(conn, sid)
        if len(pts) < 20:
            continue
        cut = pts[-1][0] - timedelta(days=366)
        item["bars"] = [[d.isoformat(), round(v, 2)] for d, v in pts if d > cut]
        vals = [v for _, v in pts]
        if len(vals) >= 50:
            item["dma50"] = round(sum(vals[-50:]) / 50, 2)
        if len(vals) >= 200:
            item["dma200"] = round(sum(vals[-200:]) / 200, 2)
        latest = max(latest or pts[-1][0], pts[-1][0])
    return latest


def export_site(engine: Engine, out: Path, base: Path = WEB / "data.json") -> dict:
    data = json.loads(base.read_text())
    with engine.connect() as conn:
        funds, nav = fund_rows(conn)
        asof = refresh_series(conn, data.get("series", {}))
    if funds:
        data["funds"], data["nav"] = funds, nav
    if asof:
        data["meta"]["asOf"] = asof.isoformat()
    data["meta"]["sample"] = False
    data["meta"]["sources"] = (
        f"Stock and index prices from NSE and BSE bhavcopy. Mutual funds: the best {len(funds) - 1} Direct Growth "
        "funds by 3-year Sharpe ratio across SEBI categories, NAVs from AMFI. Stock ratios (P/E, ROE and so on) from "
        "Screener.in, and rates, inflation and GDP from RBI and MOSPI releases as reported in the linked news, "
        f"updated by hand. Data refreshed {date.today().isoformat()}.")
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy(WEB / "index.html", out / "index.html")
    (out / "data.json").write_text(json.dumps(data, separators=(",", ":")))
    (out / ".nojekyll").write_text("")
    return {"funds": len(funds), "nav_dates": len(nav["dates"]) if funds else 0, "asof": data["meta"]["asOf"]}
