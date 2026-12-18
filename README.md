# Kosh

Research and client-proposal platform for Indian RIAs and wealth firms: the
YCharts workflow on Indian data. See the product and build plan for scope.

## What works today (MVP slice 1)

- **AMFI ingest** (`kosh/ingest/amfi.py`): parses AMFI's daily `NAVAll.txt`
  (every scheme, category, AMC, plan and option) and full NAV histories.
- **Database** (`kosh/db.py`): securities, daily prices and computed metrics,
  stored as security x metric x date. SQLite for development, Postgres in
  production (set `KOSH_DB_URL`).
- **Metrics engine** (`kosh/metrics.py`): annualised return, std dev,
  downside deviation, Sharpe, Sortino, max drawdown, beta, alpha, correlation,
  R squared, tracking error, up/down capture, trailing and rolling returns,
  and portfolio risk from the full covariance matrix (risk contribution per
  holding, diversification ratio). Definitions are in the module docstring.
- **Nightly job** (`kosh/jobs.py`): computes 1y/3y/5y metrics for every fund.
- **API** (`kosh/api.py`, FastAPI):
  - `GET /api/funds`: screener (filter by category, plan, option, search;
    sort by any metric)
  - `GET /api/funds/{code}`, `GET /api/funds/{code}/nav`
  - `GET /api/compare?codes=a,b,c`: side-by-side stats and correlation matrix
  - `POST /api/portfolio`: model portfolio stats, risk decomposition and growth
    of an amount against the benchmark
- **Web app** (`web/`): the Kosh dashboard. When served by the API, the
  Funds tab reads live from the database; other tabs still use the
  `web/data.json` snapshot until the stock and macro pipelines land.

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
.venv/bin/python -m kosh.cli compute --rf 0.06
```

## Next

1. Backfill history for all ~1,500 direct-growth schemes and schedule the nightly job.
2. Category benchmarks (Nifty Midcap 150, Smallcap 250, CRISIL debt indices).
3. NSE bhavcopy ingest for stocks and indices.
4. Risk-profile questionnaire, saved models per firm, logins.
5. Branded PDF proposals.

Benchmark note: until licensed index data is in, beta, alpha and capture are
measured against UTI Nifty 50 Index Fund (Direct Growth) as a Nifty 50 proxy.
