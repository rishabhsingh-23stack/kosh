import json
from datetime import date
from pathlib import Path

from kosh.ingest import amfi

FIX = Path(__file__).parent / "fixtures"


def test_parse_navall_reads_categories_amc_and_skips_na():
    rows = amfi.parse_navall((FIX / "NAVAll_sample.txt").read_text())
    assert [r.code for r in rows] == ["122639", "122640", "120716"]
    ppfas = rows[0]
    assert ppfas.category == "Equity Scheme - Flexi Cap Fund"
    assert ppfas.scheme_type == "Open Ended Schemes"
    assert ppfas.amc == "PPFAS Mutual Fund"
    assert ppfas.isin == "INF879O01027" and ppfas.isin_reinvest is None
    assert ppfas.nav == 95.8963 and ppfas.date == date(2026, 12, 16)
    assert (ppfas.plan, ppfas.option) == ("Direct", "Growth")
    assert rows[1].plan == "Regular"
    assert rows[2].category == "Other Scheme - Index Funds"


def test_classify_idcw():
    assert amfi.classify("X Fund - Regular Plan - IDCW Payout") == ("Regular", "IDCW")


def test_parse_mfapi_sorts_oldest_first():
    row, pts = amfi.parse_mfapi(json.loads((FIX / "mfapi/122639.json").read_text()))
    assert row["code"] == "122639" and row["amc"] == "PPFAS"
    assert row["category"] == "Equity Scheme - Flexi Cap Fund"
    assert pts[0][0] < pts[-1][0]
    assert pts[-1] == (date(2026, 12, 16), 95.8963)
