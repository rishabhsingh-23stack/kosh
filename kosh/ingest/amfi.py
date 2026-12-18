"""AMFI mutual fund data.

Two sources, both free:

* AMFI's daily NAVAll.txt: every open scheme's latest NAV, grouped under
  scheme-type/category and AMC headings.
* Per-scheme NAV history. AMFI publishes it through its NAV history report;
  mfapi.in serves the same AMFI data as JSON, which is simpler to page
  through for backfills.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

import httpx

from .. import config

_CATEGORY_RE = re.compile(r"^(?P<type>[^()]+?)\s*\((?P<cat>.+)\)\s*$")


@dataclass
class SchemeNav:
    code: str
    name: str
    isin: str | None
    isin_reinvest: str | None
    nav: float
    date: date
    amc: str | None = None
    scheme_type: str | None = None
    category: str | None = None
    plan: str | None = field(default=None)
    option: str | None = field(default=None)


def classify(name: str) -> tuple[str, str]:
    """Plan (Direct/Regular) and option (Growth/IDCW) from a scheme name."""
    n = name.lower()
    plan = "Direct" if "direct" in n else "Regular"
    option = "IDCW" if any(w in n for w in ("idcw", "dividend", "payout", "reinvest", "bonus")) else "Growth"
    return plan, option


def _parse_date(s: str) -> date:
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unrecognised date {s!r}")


def _isin(s: str) -> str | None:
    s = s.strip()
    return s if re.fullmatch(r"IN[A-Z0-9]{10}", s) else None


def parse_navall(text: str) -> list[SchemeNav]:
    """Parse AMFI's NAVAll.txt.

    Layout: a header line, then blocks of
        <Scheme type>(<Category>)
        <AMC name>
        code;isin growth;isin reinvest;name;plan;option;nav;date
    (files before December 2026 had no plan and option columns; both work).
    Rows with a non-numeric NAV (for example "N.A.") are skipped.
    """
    out: list[SchemeNav] = []
    scheme_type = category = amc = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("Scheme Code"):
            continue
        parts = [p.strip() for p in line.split(";")]
        if len(parts) >= 6 and parts[0].isdigit():
            name = parts[3]
            if len(parts) >= 8:  # current layout: ...;Scheme Name;Plan;Option;NAV;Date
                plan_s, option_s, nav_s, date_s = parts[4:8]
                name = " - ".join(x for x in (name, plan_s, option_s) if x)
            else:                # older layout: ...;Scheme Name;NAV;Date
                nav_s, date_s = parts[4:6]
            try:
                nav = float(nav_s)
                d = _parse_date(date_s)
            except ValueError:
                continue
            plan, option = classify(name)
            out.append(SchemeNav(
                code=parts[0], name=name, isin=_isin(parts[1]),
                isin_reinvest=_isin(parts[2]), nav=nav, date=d, amc=amc,
                scheme_type=scheme_type, category=category, plan=plan, option=option))
            continue
        m = _CATEGORY_RE.match(line)
        if m:
            scheme_type, category, amc = m["type"].strip(), m["cat"].strip(), None
        else:
            amc = line
    return out


def parse_mfapi(payload: dict) -> tuple[dict, list[tuple[date, float]]]:
    """Parse an mfapi.in scheme response into (security row, NAV points oldest first)."""
    meta = payload["meta"]
    name = meta["scheme_name"]
    plan, option = classify(name)
    row = {
        "kind": "fund",
        "code": str(meta["scheme_code"]),
        "isin": meta.get("isin_growth"),
        "isin_reinvest": meta.get("isin_div_reinvestment"),
        "name": name,
        "amc": (meta.get("fund_house") or "").replace(" Mutual Fund", "") or None,
        "scheme_type": meta.get("scheme_type"),
        "category": meta.get("scheme_category"),
        "plan": plan,
        "option": option,
    }
    pts = []
    for p in payload["data"]:
        try:
            pts.append((_parse_date(p["date"]), float(p["nav"])))
        except (ValueError, KeyError):
            continue
    pts.sort()
    return row, pts


def fetch_navall(client: httpx.Client | None = None) -> str:
    c = client or httpx.Client(timeout=60, follow_redirects=True)
    r = c.get(config.AMFI_NAVALL_URL)
    r.raise_for_status()
    return r.text


def fetch_history(code: str, client: httpx.Client | None = None) -> dict:
    c = client or httpx.Client(timeout=60, follow_redirects=True)
    r = c.get(config.MFAPI_URL.format(code=code))
    r.raise_for_status()
    return r.json()
