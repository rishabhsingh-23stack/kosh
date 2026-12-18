"""NSE and BSE end-of-day files (free, published after market close).

* NSE cash-market bhavcopy, UDiFF format (zipped CSV):
  https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{YYYYMMDD}_F_0000.csv.zip
* BSE cash-market bhavcopy, UDiFF format (CSV):
  https://www.bseindia.com/download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_{YYYYMMDD}_F_0000.CSV
* NSE closing values of all indices:
  https://nsearchives.nseindia.com/content/indices/ind_close_all_{DDMMYYYY}.csv

Both exchanges use the same UDiFF column names (TckrSymb, ISIN, ClsPric, ...),
so one parser reads both. Parsing is driven by the header row, so extra or
reordered columns don't break it.
"""
from __future__ import annotations

import csv
import io
import zipfile
from dataclasses import dataclass
from datetime import date, datetime

import httpx

NSE_BHAV = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
BSE_BHAV = "https://www.bseindia.com/download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_{d:%Y%m%d}_F_0000.CSV"
NSE_INDICES = "https://nsearchives.nseindia.com/content/indices/ind_close_all_{d:%d%m%Y}.csv"

# Exchanges reject requests without browser-like headers.
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}

# Equity series worth tracking: normal (EQ), trade-for-trade (BE, BZ) and SME (SM, ST).
NSE_EQUITY_SERIES = {"EQ", "BE", "BZ", "SM", "ST"}


@dataclass
class Bar:
    exchange: str
    symbol: str          # NSE ticker, or BSE scrip code
    ticker: str          # ticker as printed (BSE gives one too)
    isin: str | None
    series: str | None
    name: str | None
    date: date
    open: float | None
    high: float | None
    low: float | None
    close: float
    prev_close: float | None
    volume: float | None
    turnover: float | None


@dataclass
class IndexClose:
    name: str
    date: date
    open: float | None
    high: float | None
    low: float | None
    close: float
    pe: float | None
    pb: float | None
    div_yield: float | None


def _num(v: str | None) -> float | None:
    if v is None:
        return None
    v = v.strip().replace(",", "")
    if v in ("", "-", "NA", "N.A."):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _date(v: str) -> date:
    v = v.strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d-%b-%Y", "%d/%m/%Y", "%d%m%Y"):
        try:
            return datetime.strptime(v, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unrecognised date {v!r}")


def _rows(text: str):
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    reader.fieldnames = [f.strip() for f in reader.fieldnames or []]
    for row in reader:
        yield {k.strip(): (v or "").strip() for k, v in row.items() if k}


def parse_udiff(text: str, exchange: str) -> list[Bar]:
    """Equity rows from an NSE or BSE UDiFF cash-market bhavcopy."""
    exchange = exchange.upper()
    out = []
    for r in _rows(text):
        if r.get("FinInstrmTp", "STK") not in ("STK", ""):
            continue
        series = r.get("SctySrs") or None
        if exchange == "NSE" and series not in NSE_EQUITY_SERIES:
            continue
        close = _num(r.get("ClsPric"))
        if close is None:
            continue
        ticker = r.get("TckrSymb", "")
        symbol = ticker if exchange == "NSE" else (r.get("FinInstrmId") or ticker)
        out.append(Bar(
            exchange=exchange, symbol=symbol, ticker=ticker, isin=r.get("ISIN") or None,
            series=series, name=r.get("FinInstrmNm") or None, date=_date(r["TradDt"]),
            open=_num(r.get("OpnPric")), high=_num(r.get("HghPric")), low=_num(r.get("LwPric")),
            close=close, prev_close=_num(r.get("PrvsClsgPric")),
            volume=_num(r.get("TtlTradgVol")), turnover=_num(r.get("TtlTrfVal"))))
    return out


def parse_index_close(text: str) -> list[IndexClose]:
    """NSE's ind_close_all file: one row per index for the day."""
    out = []
    for r in _rows(text):
        close = _num(r.get("Closing Index Value"))
        name = r.get("Index Name")
        if close is None or not name:
            continue
        out.append(IndexClose(
            name=name, date=_date(r["Index Date"]), open=_num(r.get("Open Index Value")),
            high=_num(r.get("High Index Value")), low=_num(r.get("Low Index Value")), close=close,
            pe=_num(r.get("P/E")), pb=_num(r.get("P/B")), div_yield=_num(r.get("Div Yield"))))
    return out


def _client() -> httpx.Client:
    c = httpx.Client(timeout=60, headers=HEADERS, follow_redirects=True)
    # NSE sets cookies on its home page that its archive host sometimes checks.
    try:
        c.get("https://www.nseindia.com/")
    except httpx.HTTPError:
        pass
    return c


def _unzip(content: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        return z.read(name).decode("utf-8", errors="replace")


def fetch_nse_bhavcopy(d: date, client: httpx.Client | None = None) -> str | None:
    """CSV text, or None when there was no trading that day (404)."""
    r = (client or _client()).get(NSE_BHAV.format(d=d))
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return _unzip(r.content)


def fetch_bse_bhavcopy(d: date, client: httpx.Client | None = None) -> str | None:
    c = client or _client()
    r = c.get(BSE_BHAV.format(d=d), headers={"Referer": "https://www.bseindia.com/"})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.text


def fetch_nse_indices(d: date, client: httpx.Client | None = None) -> str | None:
    r = (client or _client()).get(NSE_INDICES.format(d=d))
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.text
