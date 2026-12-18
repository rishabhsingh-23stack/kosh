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


_GROUPS = [  # (prefix regex, group) checked in order
    (r"equity schemes?|elss", "Equity"),
    (r"income/debt oriented schemes?|debt schemes?|income|idf", "Debt"),
    (r"hybrid schemes?", "Hybrid"),
    (r"solution oriented schemes?( \*\*)?|children.s fund|life cycle funds", "Solution Oriented"),
    (r"other scheme - index funds|index funds", "Index Funds"),
    (r"exchange traded funds \(etfs\)|other scheme(?= - (gold etf|other +etfs))", "ETF"),
    (r"fund of funds scheme \(domestic\)|overseas fund of funds|other scheme(?= - fof)", "Fund of Funds"),
]

# Old (pre-2018) AMFI names and spelling variants -> current SEBI category names.
_SYNONYMS = {
    "elss": "ELSS (Tax Saver) Fund", "elss- tax saver fund": "ELSS (Tax Saver) Fund",
    "sectoral/ thematic": "Sectoral/Thematic Fund", "thematic fund": "Sectoral/Thematic Fund",
    "sectoral fund": "Sectoral/Thematic Fund",
    "ultra short term fund": "Ultra Short Duration Fund", "ultra short to short term fund": "Low Duration Fund",
    "short term fund": "Short Duration Fund", "medium term fund": "Medium Duration Fund",
    "medium to long term fund": "Medium to Long Duration Fund", "long term fund": "Long Duration Fund",
    "dynamic term fund": "Dynamic Bond Fund", "dynamic bond": "Dynamic Bond Fund",
    "banking and psu debt fund": "Banking and PSU Fund", "floating interest rates fund": "Floater Fund",
    "10-year constant maturity gilt fund": "Gilt Fund with 10 Year Constant Duration",
    "balanced advantage fund/ dynamic asset allocation": "Balanced Advantage Fund",
    "dynamic asset allocation or balanced advantage": "Balanced Advantage Fund",
    "multi asset allocation": "Multi Asset Allocation Fund", "equity savings": "Equity Savings Fund",
    "children's fund": "Children's Fund", "childrens' fund": "Children's Fund",
    "equity funds": "Equity", "debt funds": "Debt", "hybrid fund": "Hybrid",
    "other debt scheme": "Other Debt Fund", "other etfs": "Other ETF",
    "fof domestic": "Domestic", "fof overseas": "Overseas",
    "fund of funds scheme (domestic)": "Domestic", "fund of funds investing overseas": "Overseas",
}


def normalize_category(raw: str | None) -> str | None:
    """One name per SEBI category, as "<Group> - <Category>".

    AMFI's NAVAll mixes the current names ("Equity Scheme - Large Cap Fund")
    with older ones ("Equity Schemes - Large Cap Fund", "Income/Debt Oriented
    Schemes - Short Term Fund"), which would otherwise split one category in two.
    """
    if not raw:
        return raw
    text = re.sub(r"\s+", " ", raw.replace("\u2019", "'")).strip()
    low = text.lower()
    for pat, group in _GROUPS:
        m = re.match(rf"({pat})(\s*-\s*|$)", low)
        if m:
            rest = text[m.end():].strip()
            break
    else:
        return text
    if group == "Index Funds" and not rest:
        return "Index Funds - Equity"
    if group == "Equity" and not rest:  # bare "ELSS"
        rest = "elss"
    if group == "Debt" and not rest:
        rest = "Infrastructure Debt Fund" if low == "idf" else "Other Debt Fund"
    if group == "Solution Oriented" and low.startswith("children"):
        rest = "Children's Fund"
    name = _SYNONYMS.get(rest.lower(), rest)
    if group == "Debt" and name == "Sectoral/Thematic Fund":
        name = "Other Debt Fund"
    return f"{group} - {name}"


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
                scheme_type=scheme_type, category=normalize_category(category), plan=plan, option=option))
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
        "category": normalize_category(meta.get("scheme_category")),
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
