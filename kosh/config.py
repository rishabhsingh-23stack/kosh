"""Settings and the written definitions every metric uses.

Keeping these in one place is deliberate: advisors need to trust that a
Sharpe ratio on one screen means the same thing on every other screen.
"""
import os

DB_URL = os.environ.get("KOSH_DB_URL", "sqlite:///kosh.db")

# Trading days used to annualise daily statistics.
TRADING_DAYS = 252

# Default annual risk-free rate (decimal). RBI repo rate, 6.00% since 4 Dec 2026.
# Callers can override per request.
RISK_FREE = float(os.environ.get("KOSH_RISK_FREE", "0.06"))

# Look-back windows in years, computed nightly.
WINDOWS = {"1y": 1, "3y": 3, "5y": 5}

# Benchmark used for beta, alpha, correlation and capture ratios until
# licensed index data is available: UTI Nifty 50 Index Fund, Direct Growth.
DEFAULT_BENCHMARK = os.environ.get("KOSH_BENCHMARK", "120716")

AMFI_NAVALL_URL = "https://portal.amfiindia.com/spages/NAVAll.txt"
MFAPI_URL = "https://api.mfapi.in/mf/{code}"

# How many funds Kosh tracks in depth (the "universe"). See jobs.select_universe.
UNIVERSE_SIZE = int(os.environ.get("KOSH_UNIVERSE", "333"))
