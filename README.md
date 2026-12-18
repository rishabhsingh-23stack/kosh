# Kosh

Research and client-proposal platform for Indian RIAs and wealth firms: the
YCharts workflow on Indian data. See the product and build plan for scope.

## What works today (MVP slice 1)

- **AMFI ingest** (`kosh/ingest/amfi.py`): parses AMFI's daily `NAVAll.txt`
  (every scheme, category, AMC, plan and option) and full NAV histories.
- **NSE / BSE ingest** (`kosh/ingest/exchange.py`): the official daily
  UDiFF bhavcopy files from both exchanges (NSE is the primary listing; BSE
  adds BSE-only companies) and NSE's closing values for every index.
- **Database** (`kosh/db.py`): securities, daily prices and computed metrics,
  stored as security x metric x date. SQLite for development, Postgres in
  production (set `KOSH_DB_URL`).
- **Metrics engine** (`kosh/metrics.py`): annualised return, std dev,
  downside deviation, Sharpe, Sortino, max drawdown, beta, alpha, correlation,
  R squared, tracking error, up/down capture, trailing and rolling returns,
  and portfolio risk from the full covariance matrix (risk contribution per
  holding, diversification ratio). Definitions are in the module docstring.
- **Nightly job** (`kosh/jobs.py`): computes 1y/3y/5y metrics for every fund,
  stock and index (stocks and indices against Nifty 50).
- **API** (`kosh/api.py`, FastAPI):
  - `GET /api/funds`: screener (filter by category, plan, option, search;
    sort by any metric)
  - `GET /api/funds/{code}`, `GET /api/funds/{code}/nav`
  - `GET /api/compare?codes=a,b,c`: side-by-side stats and correlation matrix
  - `GET /api/stocks`, `GET /api/indices`: the same screener for equities and indices
  - `GET /api/stocks/{symbol}/prices`, `GET /api/indices/{name}/prices`
  - `POST /api/portfolio`: model portfolio stats, risk decomposition and growth
    of an amount against the benchmark
- **Web app** (`web/`): the Kosh dashboard. When served by the API, the
  Funds and Markets tabs read live from the database. Stock ratios (P/E,
  ROE...) and the Economy tab still come from the `web/data.json` snapshot.

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m kosh.cli seed          # 10 real funds from tests/fixtures
.venv/bin/python -m kosh.cli serve         # http://localhost:8000
.venv/bin/python -m pytest
```

With internet access, load real AMFI data instead of the sample:

```bash
.venv/bin/python -m kosh.cli load-navall               # every scheme's latest NAV
.venv/bin/python -m kosh.cli load-history 122639 120716 # full history per scheme code
.venv/bin/python -m kosh.cli load-exchange --from 2025-12-01 --to 2026-12-17
.venv/bin/python -m kosh.cli compute --rf 0.06
.venv/bin/python -m kosh.cli backfill-funds            # full history of every Direct Growth fund (resumable)
.venv/bin/python -m kosh.cli nightly                   # everything the nightly job does
```

## Nightly data job and website

`.github/workflows/nightly.yml` runs `kosh.cli nightly` at midnight IST,
Tuesday to Saturday, on GitHub Actions. It loads AMFI NAVAll, downloads the full
history of any tracked fund it has not seen, tries the NSE/BSE bhavcopy for the last few days, and recomputes every
metric. The database is kept as `kosh.db.gz` on the `data` release of this repo,
so the prototype needs no paid server. Start it by hand from the Actions tab
with "Run workflow". If the exchanges refuse the download, fund data and
metrics still update. After that, `kosh.cli export-site` writes the dashboard
(`web/index.html` plus a fresh `data.json`) and the workflow deploys it to GitHub
Pages, so the public site always shows last night's data.

**Tracked funds.** Kosh tracks the best 333 Direct Growth funds in depth
(`KOSH_UNIVERSE` changes the number). The first run downloads every Direct
Growth fund's history once, ranks them by 3-year Sharpe ratio, shares the 333
seats across categories in proportion to their size (at least one each; liquid,
overnight, ETFs and fund-of-funds left out), keeps those and the Nifty 50
benchmark fund, and deletes the rest. Re-pick any time with
`kosh.cli select-universe` or the workflow's "Re-pick the best 333 funds" box.

## Next

1. Logins and per-firm saved models (needs a server rather than a static site).
2. Category benchmarks (Nifty Midcap 150, Smallcap 250, CRISIL debt indices).
3. Corporate actions (splits, bonuses) to adjust stock price history.
4. Risk-profile questionnaire, saved models per firm, logins.
5. Branded PDF proposals.

Benchmark note: until licensed index data is in, beta, alpha and capture are
measured against UTI Nifty 50 Index Fund (Direct Growth) as a Nifty 50 proxy.
