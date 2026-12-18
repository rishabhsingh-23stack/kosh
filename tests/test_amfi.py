import json
from datetime import date
from pathlib import Path

from kosh.ingest import amfi

FIX = Path(__file__).parent / "fixtures"


def test_parse_navall_reads_categories_amc_and_skips_na():
    rows = amfi.parse_navall((FIX / "NAVAll_sample.txt").read_text())
    assert [r.code for r in rows] == ["122639", "122640", "120716"]
    ppfas = rows[0]
    assert ppfas.category == "Equity - Flexi Cap Fund"
    assert ppfas.scheme_type == "Open Ended Schemes"
    assert ppfas.amc == "PPFAS Mutual Fund"
    assert ppfas.isin == "INF879O01027" and ppfas.isin_reinvest is None
    assert ppfas.nav == 95.8963 and ppfas.date == date(2026, 12, 16)
    assert (ppfas.plan, ppfas.option) == ("Direct", "Growth")
    assert rows[1].plan == "Regular"
    assert rows[2].category == "Index Funds - Equity"


def test_classify_idcw():
    assert amfi.classify("X Fund - Regular Plan - IDCW Payout") == ("Regular", "IDCW")


def test_parse_mfapi_sorts_oldest_first():
    row, pts = amfi.parse_mfapi(json.loads((FIX / "mfapi/122639.json").read_text()))
    assert row["code"] == "122639" and row["amc"] == "PPFAS"
    assert row["category"] == "Equity - Flexi Cap Fund"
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


def test_select_universe_picks_best_spread_across_categories_and_prunes(tmp_path):
    from sqlalchemy import func, select
    from kosh import config, db, jobs
    engine = db.get_engine(f"sqlite:///{tmp_path}/u.db")
    for f in sorted((FIX / "mfapi").glob("*.json")):
        jobs.load_history(engine, json.loads(f.read_text()))
    with engine.begin() as conn:  # mfapi has no scheme_type for some funds; mark all open-ended
        conn.execute(db.securities.update().values(scheme_type="Open Ended Schemes"))
    jobs.compute_all(engine, kinds=("fund",))
    assert jobs.tracked_codes(engine) is None

    n = jobs.select_universe(engine, n=5)
    with engine.connect() as conn:
        u = conn.execute(select(db.universe.c.rank, db.universe.c.category, db.universe.c.score)
                         .order_by(db.universe.c.rank)).all()
        priced = set(conn.execute(select(db.securities.c.code).join(
            db.prices, db.prices.c.security_id == db.securities.c.id).distinct()).scalars())
    assert n == len(u) == 5
    for cat in {r.category for r in u}:                   # rank is 1, 2, ... by Sharpe within a category
        rs = [r for r in u if r.category == cat]
        assert [r.rank for r in sorted(rs, key=lambda r: -r.score)] == list(range(1, len(rs) + 1))
    assert len({r.category for r in u}) >= 3                 # spread, not one hot category
    tracked = jobs.tracked_codes(engine)
    assert config.DEFAULT_BENCHMARK in tracked and len(tracked) <= 6
    assert priced == tracked                                 # everyone else's history pruned
    assert set(jobs.backfill_candidates(engine, min_points=10**9)) <= tracked


def test_parse_navall_current_layout_with_plan_and_option_columns():
    rows = amfi.parse_navall((FIX / "NAVAll_2026_sample.txt").read_text())
    assert [r.code for r in rows] == ["129008", "129006", "129009", "143263", "143269"]
    f = rows[0]
    assert f.name == "Franklin India Banking & PSU Debt Fund - Direct Plan - Growth"
    assert (f.plan, f.option, f.nav, f.date) == ("Direct", "Growth", 25.5212, date(2026, 12, 17))
    assert f.category == "Debt - Banking and PSU Fund" and f.amc == "Franklin Templeton Mutual Fund"
    assert f.isin == "INF090I01KR8" and rows[2].isin_reinvest == "INF090I01KT4"
    assert (rows[1].plan, rows[2].option, rows[3].option) == ("Regular", "IDCW", "IDCW")
    assert (rows[4].plan, rows[4].option, rows[4].category) == ("Direct", "Growth", "Debt - Liquid Fund")


def test_normalize_category_merges_old_and_new_amfi_names():
    n = amfi.normalize_category
    assert n("Equity Scheme - Large Cap Fund") == n("Equity Schemes - Large Cap Fund") == "Equity - Large Cap Fund"
    assert n("Income/Debt Oriented Schemes - Short Term Fund") == n("Debt Scheme - Short Duration Fund") \
        == "Debt - Short Duration Fund"
    assert n("Hybrid Schemes - Balanced Advantage Fund/ Dynamic Asset Allocation") \
        == n("Hybrid Scheme - Dynamic Asset Allocation or Balanced Advantage") == "Hybrid - Balanced Advantage Fund"
    assert n("ELSS") == n("Equity Schemes - ELSS- Tax Saver Fund") == "Equity - ELSS (Tax Saver) Fund"
    assert n("Equity Schemes - Thematic Fund") == n("Equity Scheme - Sectoral/ Thematic") == "Equity - Sectoral/Thematic Fund"
    assert n("Index Funds - Equity") == n("Index Funds - Equity Funds") == "Index Funds - Equity"
    assert n("Solution Oriented Schemes ** - Retirement Fund") == "Solution Oriented - Retirement Fund"
    assert n("Children\u2019s Fund - Childrens' Fund") == "Solution Oriented - Children's Fund"
    assert n("Other Scheme - FoF Overseas") == "Fund of Funds - Overseas"


def test_export_site_writes_page_and_fresh_data(tmp_path):
    from kosh import db, jobs
    from kosh.export import export_site
    engine = db.get_engine(f"sqlite:///{tmp_path}/e.db")
    for f in sorted((FIX / "mfapi").glob("*.json")):
        jobs.load_history(engine, json.loads(f.read_text()))
    out = export_site(engine, tmp_path / "site")
    data = json.loads((tmp_path / "site/data.json").read_text())
    assert out["funds"] == len(data["funds"]) >= 1          # no universe yet: just the benchmark fund
    assert (tmp_path / "site/index.html").exists()
    assert all(len(v) == len(data["nav"]["dates"]) for v in data["nav"]["v"].values())
