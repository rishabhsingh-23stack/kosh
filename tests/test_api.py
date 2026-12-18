import os

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "kosh.db"
    os.environ["KOSH_DB_URL"] = f"sqlite:///{path}"
    from kosh import cli
    cli.main(["--db", os.environ["KOSH_DB_URL"], "seed"])
    import importlib
    import kosh.api
    importlib.reload(kosh.api)
    return TestClient(kosh.api.app)


def test_screener_sorts_by_sharpe(client):
    r = client.get("/api/funds", params={"window": "3y", "sort": "sharpe"}).json()
    assert r["total"] == 10
    sharpe = [row["metrics"]["sharpe"] for row in r["rows"]]
    assert sharpe == sorted(sharpe, reverse=True)
    top = r["rows"][0]
    assert top["nav"] > 0 and top["nav_date"].startswith("2026-12")
    assert {"ret", "sd", "sortino", "beta", "mdd", "tr_1y"} <= set(top["metrics"])


def test_category_filter_and_search(client):
    cats = {c["category"] for c in client.get("/api/categories").json()}
    assert "Equity Scheme - Small Cap Fund" in cats
    r = client.get("/api/funds", params={"category": "Equity Scheme - Small Cap Fund"}).json()
    assert r["total"] == 2
    r = client.get("/api/funds", params={"q": "parag"}).json()
    assert [x["code"] for x in r["rows"]] == ["122639"]


def test_fund_detail_and_nav(client):
    d = client.get("/api/funds/122639").json()
    assert d["metrics"]["3y"]["sd"] > 0 and d["trailing"]["1y"] is not None
    nav = client.get("/api/funds/122639/nav", params={"years": 1, "every": 5}).json()
    assert nav[-1][0] == d["nav_date"]
    assert client.get("/api/funds/1").status_code == 404


def test_compare_returns_correlation_matrix(client):
    r = client.get("/api/compare", params={"codes": "122639,120692,120716", "window": "3y"}).json()
    mtx = r["correlation"]["matrix"]
    assert len(mtx) == 3 and mtx[0][0] == pytest.approx(1)
    assert r["stats"]["120716"]["beta"] == pytest.approx(1)
    assert r["stats"]["120692"]["sd"] < r["stats"]["122639"]["sd"]  # bond fund calmer than equity


def test_portfolio_blend_is_less_volatile_than_equity_alone(client):
    body = {"holdings": [{"code": "122639", "weight": 60}, {"code": "120692", "weight": 40}], "window": "3y"}
    r = client.post("/api/portfolio", json=body).json()
    eq = client.get("/api/compare", params={"codes": "122639"}).json()["stats"]["122639"]
    assert r["stats"]["sd"] < eq["sd"]
    assert r["weights"]["122639"] == pytest.approx(0.6)
    assert r["growth"][0][1] == pytest.approx(1_000_000)
    assert r["risk"]["diversification_ratio"] > 1


def test_stock_screener_and_prices(client):
    r = client.get("/api/stocks", params={"window": "1y", "sort": "sharpe"}).json()
    assert r["total"] == 10
    top = r["rows"][0]
    assert top["metrics"]["beta"] is not None and top["nav"] > 0
    idx = client.get("/api/indices").json()
    assert "Nifty 50" in {x["code"] for x in idx["rows"]}
    nifty = next(x for x in idx["rows"] if x["code"] == "Nifty 50")
    assert nifty["metrics"]["beta"] == pytest.approx(1)
    px = client.get("/api/stocks/RELIANCE/prices", params={"years": 1}).json()
    assert px[-1] == ["2026-12-17", 1244.0]
