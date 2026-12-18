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


def test_backfill_loads_direct_growth_and_is_resumable(tmp_path, monkeypatch):
    from kosh import db, jobs
    engine = db.get_engine(f"sqlite:///{tmp_path}/k.db")
    jobs.load_navall(engine, (FIX / "NAVAll_sample.txt").read_text())
    todo = jobs.backfill_candidates(engine)
    assert todo == ["120716", "122639"]          # Direct Growth only; Regular 122640 left out
    assert "122640" in jobs.backfill_candidates(engine, all_plans=True)

    calls = []

    def fake_fetch(code):
        calls.append(code)
        if code == "120716":
            raise RuntimeError("timeout")       # keeps failing: skipped, not fatal
        return json.loads((FIX / f"mfapi/{code}.json").read_text())

    monkeypatch.setattr(jobs.time, "sleep", lambda s: None)   # no waiting between retries
    done = jobs.backfill_funds(engine, todo, fetch=fake_fetch, workers=2)
    assert list(done) == ["122639"] and done["122639"] > 500
    assert calls.count("120716") == 3
    assert jobs.backfill_candidates(engine) == ["120716"]   # re-run only picks up what is missing
