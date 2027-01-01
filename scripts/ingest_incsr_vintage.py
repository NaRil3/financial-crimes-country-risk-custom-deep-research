#!/usr/bin/env python3
"""
CLI ingester for multi-vintage US Dept. of State INCSR Volume I & II reports (`UD-003`, Milestone M3).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.vault import IncsrVintageStore


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(
        description="Ingest an annual US State Dept INCSR PDF/HTML/Markdown vintage with supersession pointers"
    )
    parser.add_argument("input_file", help="Path to annual INCSR PDF, HTML, or Markdown file")
    parser.add_argument("--year", type=int, required=True, help="4-digit INCSR publication year (e.g., 2025)")
    parser.add_argument(
        "--volume",
        choices=["VOL1_NARCOTICS", "VOL2_MONEY_LAUNDERING"],
        default="VOL2_MONEY_LAUNDERING",
        help="INCSR volume identifier (default: VOL2_MONEY_LAUNDERING)",
    )
    parser.add_argument(
        "--url",
        default="https://www.state.gov/international-narcotics-control-strategy-report/",
        help="Canonical state.gov report URL",
    )
    parser.add_argument(
        "--db",
        default=str(settings.incsr_vault_db_path),
        help="Target SQLite path (default: INCSR_VAULT_DB_PATH)",
    )
    args = parser.parse_args()

    with IncsrVintageStore(args.db) as store:
        ingested = store.ingest_vintage_file(
            args.input_file,
            vintage_year=args.year,
            volume=args.volume,
            source_url=args.url,
        )
        print(
            f"Ingested {ingested} country chapters for {args.volume} ({args.year}) into {args.db}"
        )


if __name__ == "__main__":
    main()
