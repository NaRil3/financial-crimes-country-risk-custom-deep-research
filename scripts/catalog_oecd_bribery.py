#!/usr/bin/env python3
"""
CLI cataloger and ingester for OECD Working Group on Bribery Phase 1–4 Country Monitoring
Reports (`OECD-WGB`, `UD-022`, `LD-017`, Milestone M9).

Supports:
  1. Harvesting / refreshing `data/seeders/oecd_wgb_evaluations.json` from Crossref's CC0-1.0
     REST API (`DOI prefix 10.1787`, `--fetch-crossref`).
  2. Seeding `AuthorityLedgerStore` (`--ledger-db`) and `LiveEvidenceStore` (`--live-db`) from
     the committed CC0 catalog JSON.
  3. Ingesting offline full-text OECD Phase 1–4 evaluation PDF/Markdown reports (`--report-file`).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.ingestion.live_store import LiveEvidenceStore
from fincrime_research.ledger import (
    AuthorityLedgerStore,
    fetch_oecd_wgb_crossref_catalog,
    ingest_oecd_wgb_catalog_snapshots,
    ingest_oecd_wgb_report_file,
    load_oecd_wgb_snapshot_json,
    register_oecd_wgb_catalog_in_store,
    save_oecd_wgb_snapshot_json,
    seed_v03_ledger,
)


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
    default_json = REPO_ROOT / "data" / "seeders" / "oecd_wgb_evaluations.json"

    parser = argparse.ArgumentParser(
        description="Catalog and ingest OECD Working Group on Bribery Phase 1-4 evaluations"
    )
    parser.add_argument(
        "--catalog-json",
        default=str(default_json),
        help="Path to CC0 OECD WGB catalog JSON (default: data/seeders/oecd_wgb_evaluations.json)",
    )
    parser.add_argument(
        "--fetch-crossref",
        action="store_true",
        help="Query Crossref CC0 REST API (prefix 10.1787) and write --catalog-json",
    )
    parser.add_argument(
        "--ledger-db",
        default="",
        help="Optional AuthorityLedgerStore SQLite path to upsert OECD-WGB catalog URLs",
    )
    parser.add_argument(
        "--live-db",
        default=str(settings.live_evidence_db_path) if settings.live_evidence_db_path else "",
        help="Optional LiveEvidenceStore SQLite path to ingest per-Party monitoring profiles",
    )
    parser.add_argument(
        "--skip-live-catalog",
        action="store_true",
        help="Do not ingest per-Party catalog snapshots into --live-db",
    )
    parser.add_argument(
        "--report-file",
        default="",
        help="Optional path to a full OECD Phase 1-4 report PDF or Markdown file to slice into --live-db",
    )
    parser.add_argument("--report-country", default="", help="ISO code or country name for --report-file")
    parser.add_argument("--report-phase", default="Phase 4", help="Phase label for --report-file (e.g. 'Phase 4')")
    parser.add_argument("--report-date", default="", help="Publication date YYYY-MM-DD for --report-file")
    parser.add_argument(
        "--report-url",
        default="https://www.oecd-ilibrary.org/governance/implementing-the-oecd-anti-bribery-convention_19900120",
        help="Canonical OECD/iLibrary URL for --report-file",
    )
    args = parser.parse_args()

    catalog_path = Path(args.catalog_json)
    if args.fetch_crossref:
        records = fetch_oecd_wgb_crossref_catalog()
        save_oecd_wgb_snapshot_json(records, catalog_path)
        parties = len({r.jurisdiction_iso2 for r in records})
        print(
            f"[OECD-WGB] Harvested {len(records)} evaluations across {parties} Convention Parties -> {catalog_path}"
        )
    elif catalog_path.is_file():
        records = load_oecd_wgb_snapshot_json(catalog_path)
    else:
        records = []

    if args.ledger_db and records:
        with AuthorityLedgerStore(args.ledger_db) as ledger:
            seed_v03_ledger(ledger)
            upserted = register_oecd_wgb_catalog_in_store(ledger, records)
            print(f"[OECD-WGB] Registered {upserted} URLs in {args.ledger_db}")

    if args.live_db:
        with LiveEvidenceStore(args.live_db) as live_store:
            if records and not args.skip_live_catalog:
                p_cnt, s_cnt = ingest_oecd_wgb_catalog_snapshots(live_store, records)
                print(
                    f"[OECD-WGB] Ingested {p_cnt} Party monitoring profiles ({s_cnt} slices) into {args.live_db}"
                )
            if args.report_file:
                if not args.report_country or not args.report_date:
                    parser.error("--report-country and --report-date are required with --report-file")
                r_slices = ingest_oecd_wgb_report_file(
                    live_store,
                    args.report_file,
                    jurisdiction_code_or_name=args.report_country,
                    phase_label=args.report_phase,
                    pub_date=args.report_date,
                    canonical_url=args.report_url,
                )
                print(
                    f"[OECD-WGB] Sliced {r_slices} evidence windows from {args.report_file} into {args.live_db}"
                )


if __name__ == "__main__":
    main()
