from datetime import date
from pathlib import Path

from kosh import db, jobs
from kosh.ingest import exchange

FIX = Path(__file__).parent / "fixtures"


def test_parse_nse_udiff_keeps_equity_series_only():
    bars = exchange.parse_udiff((FIX / "nse_udiff_sample.csv").read_text(), "NSE")
    assert [b.symbol for b in bars] == ["RELIANCE", "TCS"]
    r = bars[0]
    assert r.isin == "INE002A01018" and r.close == 1244.0 and r.prev_close == 1240.0
    assert r.date == date(2026, 12, 17) and r.volume == 19_000_000


def test_parse_bse_uses_scrip_code():
    bars = exchange.parse_udiff((FIX / "bse_udiff_sample.csv").read_text(), "BSE")
    assert [b.symbol for b in bars] == ["500325", "543999"]
    assert bars[0].ticker == "RELIANCE"


def test_parse_index_close():
    rows = exchange.parse_index_close((FIX / "ind_close_all_sample.csv").read_text())
    assert [r.name for r in rows] == ["Nifty 50", "Nifty Bank", "Nifty Midcap 150"]
    assert rows[0].close == 25660.25 and rows[0].pe == 21.10 and rows[0].date == date(2026, 12, 17)


def test_bse_duplicate_of_nse_listing_is_skipped(tmp_path):
    engine = db.get_engine(f"sqlite:///{tmp_path/'x.db'}")
    jobs.load_bhavcopy(engine, (FIX / "nse_udiff_sample.csv").read_text(), "NSE")
    jobs.load_bhavcopy(engine, (FIX / "bse_udiff_sample.csv").read_text(), "BSE")
    jobs.load_indices(engine, (FIX / "ind_close_all_sample.csv").read_text())
    with engine.connect() as c:
        codes = sorted(r.code for r in c.execute(db.securities.select().where(db.securities.c.kind == "stock")))
        idx = c.execute(db.securities.select().where(db.securities.c.kind == "index")).all()
    assert codes == ["BSE:543999", "RELIANCE", "TCS"]
    assert len(idx) == 3


def test_url_patterns():
    d = date(2026, 12, 17)
    assert exchange.NSE_BHAV.format(d=d).endswith("BhavCopy_NSE_CM_0_0_0_20261217_F_0000.csv.zip")
    assert exchange.NSE_INDICES.format(d=d).endswith("ind_close_all_17122026.csv")
