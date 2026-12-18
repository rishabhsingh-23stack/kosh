"""Command line: python -m kosh.cli <command>."""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from . import config, db, jobs
from .ingest import amfi


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="kosh")
    p.add_argument("--db", default=config.DB_URL, help="database URL (default: %(default)s)")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("load-navall", help="load AMFI NAVAll.txt (latest NAV of every scheme)")
    a.add_argument("--file", help="read a saved NAVAll.txt instead of downloading it")
    h = sub.add_parser("load-history", help="load full NAV history for scheme codes")
    h.add_argument("codes", nargs="*", help="AMFI scheme codes to download")
    h.add_argument("--dir", help="load every <code>.json saved from mfapi.in in this folder")
    e = sub.add_parser("load-exchange", help="load NSE/BSE bhavcopy and NSE index closes")
    e.add_argument("--from", dest="start", help="first date YYYY-MM-DD (downloads from NSE and BSE)")
    e.add_argument("--to", dest="end", help="last date YYYY-MM-DD (default: --from)")
    e.add_argument("--nse-file", help="a saved NSE UDiFF bhavcopy CSV")
    e.add_argument("--bse-file", help="a saved BSE UDiFF bhavcopy CSV")
    e.add_argument("--indices-file", help="a saved NSE ind_close_all CSV")
    e.add_argument("--no-bse", action="store_true", help="skip BSE downloads")
    b = sub.add_parser("backfill-funds", help="download full NAV history for every open-ended fund")
    b.add_argument("--all-plans", action="store_true", help="include Regular and IDCW plans")
    b.add_argument("--workers", type=int, default=8, help="parallel downloads")
    b.add_argument("--limit", type=int, help="only this many funds (for a trial run)")
    n = sub.add_parser("nightly", help="the scheduled job: NAVAll, new fund history, exchange data, metrics")
    n.add_argument("--no-exchange", action="store_true", help="skip NSE/BSE downloads")
    n.add_argument("--exchange-days", type=int, default=5, help="how many past days of bhavcopy to (re)load")
    n.add_argument("--rebuild-universe", action="store_true", help="re-pick the tracked funds")
    u = sub.add_parser("select-universe", help="pick the best funds to track (needs fund metrics)")
    u.add_argument("-n", type=int, default=config.UNIVERSE_SIZE)
    u.add_argument("--no-prune", action="store_true", help="keep data for funds not chosen")
    x = sub.add_parser("export-site", help="write the static website (index.html + data.json) from the database")
    x.add_argument("--out", default="site", help="output folder (default: %(default)s)")
    c = sub.add_parser("compute", help="compute all metrics")
    c.add_argument("--rf", type=float, default=config.RISK_FREE, help="risk-free rate, decimal")
    sub.add_parser("seed", help="load the sample fund histories in tests/fixtures and compute metrics")
    s = sub.add_parser("serve", help="run the API and web app")
    s.add_argument("--port", type=int, default=8000)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    engine = db.get_engine(args.db)

    if args.cmd == "load-navall":
        text = Path(args.file).read_text() if args.file else amfi.fetch_navall()
        print(f"loaded {jobs.load_navall(engine, text)} schemes")
    elif args.cmd in ("load-history", "seed"):
        folder = Path(__file__).resolve().parent.parent / "tests/fixtures/mfapi" if args.cmd == "seed" else \
            (Path(args.dir) if args.dir else None)
        payloads = [json.loads(f.read_text()) for f in sorted(folder.glob("*.json"))] if folder else []
        payloads += [amfi.fetch_history(code) for code in getattr(args, "codes", [])]
        for pl in payloads:
            _, n = jobs.load_history(engine, pl)
            print(f"{pl['meta']['scheme_code']}: {n} NAVs  {pl['meta']['scheme_name']}")
        if args.cmd == "seed":
            from datetime import date
            data = json.loads((folder.parent / "exchange_1y.json").read_text())
            with engine.begin() as conn:
                for code, item in data.items():
                    sid = db.upsert_security(conn, engine, {"kind": item["kind"], "code": code, "name": item["name"]})
                    db.upsert_prices(conn, engine, sid, [(date.fromisoformat(d), v) for d, v in item["prices"]])
            print(f"loaded {len(data)} stocks and indices (1 year of NSE closes)")
            print(f"computed {jobs.compute_all(engine)} metric values")
    elif args.cmd == "load-exchange":
        from datetime import date, timedelta
        import time
        from .ingest import exchange
        for path, fn in ((args.nse_file, lambda t: jobs.load_bhavcopy(engine, t, "NSE")),
                         (args.bse_file, lambda t: jobs.load_bhavcopy(engine, t, "BSE")),
                         (args.indices_file, lambda t: jobs.load_indices(engine, t))):
            if path:
                print(f"{path}: {fn(Path(path).read_text())} rows")
        if args.start:
            d, end = date.fromisoformat(args.start), date.fromisoformat(args.end or args.start)
            client = exchange._client()
            while d <= end:
                if d.weekday() < 5:
                    msg = jobs.load_exchange_day(engine, d, client, bse=not args.no_bse)
                    print(f"{d}: " + (", ".join(msg) or "no trading"))
                    time.sleep(1)  # be polite to the exchanges
                d += timedelta(days=1)
    elif args.cmd == "backfill-funds":
        print(f"NAVAll: {jobs.load_navall(engine, amfi.fetch_navall())} schemes")  # names and categories
        codes = jobs.backfill_candidates(engine, all_plans=args.all_plans)[: args.limit]
        print(f"{len(codes)} funds need history")
        done = jobs.backfill_funds(engine, codes, workers=args.workers)
        print(f"loaded {len(done)} funds, {sum(done.values())} NAVs")
    elif args.cmd == "nightly":
        for k, v in jobs.nightly(engine, exchanges=not args.no_exchange, days_back=args.exchange_days,
                                 rebuild_universe=args.rebuild_universe).items():
            print(f"{k}: {v}")
    elif args.cmd == "select-universe":
        print(f"tracking {jobs.select_universe(engine, n=args.n, prune=not args.no_prune)} funds")
    elif args.cmd == "export-site":
        from .export import export_site
        print(export_site(engine, Path(args.out)))
    elif args.cmd == "compute":
        print(f"computed {jobs.compute_all(engine, rf=args.rf)} metric values")
    elif args.cmd == "serve":
        import os
        import uvicorn
        os.environ["KOSH_DB_URL"] = args.db
        uvicorn.run("kosh.api:app", host="0.0.0.0", port=args.port)


if __name__ == "__main__":
    main()
