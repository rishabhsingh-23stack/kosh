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
            print(f"computed {jobs.compute_all(engine)} metric values")
    elif args.cmd == "compute":
        print(f"computed {jobs.compute_all(engine, rf=args.rf)} metric values")
    elif args.cmd == "serve":
        import os
        import uvicorn
        os.environ["KOSH_DB_URL"] = args.db
        uvicorn.run("kosh.api:app", host="0.0.0.0", port=args.port)


if __name__ == "__main__":
    main()
