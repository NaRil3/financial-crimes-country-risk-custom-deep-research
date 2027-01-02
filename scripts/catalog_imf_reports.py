#!/usr/bin/env python3
"""
CLI cataloger and ingester for IMF Article IV Staff Reports (`IMF-A4`) and IMF Financial Sector
Assessment Program — FSSA, Basel Core Principles DAR/ROSC & AML/CFT Technical Notes
(`IMF-FSAP-BCP`, `UD-003`, `UD-026`, Milestone M13).

Supports:
  1. Harvesting / refreshing `data/seeders/imf_country_reports.json` from Crossref's CC0-1.0
     REST API (`ISSN 1934-7685` / `DOI prefix 10.5089`, `--fetch-crossref`).
  2. Seeding `AuthorityLedgerStore` (`--ledger-db`) and `LiveEvidenceStore` (`--live-db`) from
     the committed CC0 catalog JSON.
  3. Ingesting offline full-text IMF Article IV or FSAP/BCP PDF/Markdown reports (`--report-file`).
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
    fetch_imf_crossref_catalog,
    ingest_imf_catalog_snapshots,
    ingest_imf_report_file,
    load_imf_snapshot_json,
    register_imf_catalog_in_store,
    save_imf_snapshot_json,
    seed_v03_ledger,
)


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
    default_json = REPO_ROOT / "data" / "seeders" / "imf_country_reports.json"

    parser = argparse.ArgumentParser(
        description="Catalog and ingest IMF Article IV (IMF-A4) and FSAP/Basel Core Principles (IMF-FSAP-BCP) reports"
    )
    parser.add_argument(
        "--catalog-json",
        default=str(default_json),
        help="Path to CC0 IMF catalog JSON (default: data/seeders/imf_country_reports.json)",
    )
    parser.add_argument(
        "--fetch-crossref",
        action="store_true",
        help="Query Crossref CC0 REST API (ISSN 1934-7685 / prefix 10.5089) and write --catalog-json",
    )
    parser.add_argument(
        "--from-pub-date",
        default="2015-01-01",
        help="Earliest Crossref publication date YYYY-MM-DD when --fetch-crossref is set (default: 2015-01-01)",
    )
    parser.add_argument(
        "--max-a4-vintages",
        type=int,
        default=3,
        help="Maximum recent Article IV vintages retained per jurisdiction in seed JSON (default: 3)",
    )
    parser.add_argument(
        "--ledger-db",
        default="",
        help="Optional AuthorityLedgerStore SQLite path to upsert IMF-A4 and IMF-FSAP-BCP catalog URLs",
    )
    parser.add_argument(
        "--live-db",
        default=str(settings.live_evidence_db_path) if settings.live_evidence_db_path else "",
        help="Optional LiveEvidenceStore SQLite path to ingest per-jurisdiction IMF surveillance profiles",
    )
    parser.add_argument(
        "--skip-live-catalog",
        action="store_true",
        help="Do not ingest per-jurisdiction catalog snapshots into --live-db",
    )
    parser.add_argument(
        "--report-file",
        default="",
        help="Optional path to a full IMF Article IV or FSAP/BCP PDF or Markdown file to slice into --live-db",
    )
    parser.add_argument("--report-country", default="", help="ISO code or country name for --report-file")
    parser.add_argument(
        "--report-source-id",
        choices=["IMF-A4", "IMF-FSAP-BCP"],
        default="IMF-FSAP-BCP",
        help="Authority Ledger source_id for --report-file (default: IMF-FSAP-BCP)",
    )
    parser.add_argument(
        "--report-label",
        default="IMF FSAP / Article IV Staff Report",
        help="Report heading label for --report-file",
    )
    parser.add_argument("--report-date", default="", help="Publication date YYYY-MM-DD for --report-file")
    parser.add_argument(
        "--report-url",
        default="https://elibrary.imf.org/view/journals/002/002-overview.xml",
        help="Canonical elibrary.imf.org / imf.org URL for --report-file",
    )
    args = parser.parse_args()

    catalog_path = Path(args.catalog_json)
    if args.fetch_crossref:
        records = fetch_imf_crossref_catalog(
            from_pub_date=args.from_pub_date,
            max_a4_vintages_per_country=args.max_a4_vintages if args.max_a4_vintages > 0 else None,
        )
        save_imf_snapshot_json(records, catalog_path)
        jurs = len({r.jurisdiction_iso2 for r in records})
        a4_n = sum(1 for r in records if r.source_id == "IMF-A4")
        fsap_n = sum(1 for r in records if r.source_id == "IMF-FSAP-BCP")
        print(
            f"[IMF-CATALOG] Harvested {len(records)} reports ({a4_n} IMF-A4, {fsap_n} IMF-FSAP-BCP) "
            f"across {jurs} jurisdictions -> {catalog_path}"
        )
    elif catalog_path.is_file():
        records = load_imf_snapshot_json(catalog_path)
    else:
        records = []

    if args.ledger_db and records:
        with AuthorityLedgerStore(args.ledger_db) as ledger:
            seed_v03_ledger(ledger)
            upserted = register_imf_catalog_in_store(ledger, records)
            print(f"[IMF-CATALOG] Registered {upserted} URLs in {args.ledger_db}")

    if args.live_db:
        with LiveEvidenceStore(args.live_db) as live_store:
            if records and not args.skip_live_catalog:
                snap_cnt, s_cnt = ingest_imf_catalog_snapshots(live_store, records)
                print(
                    f"[IMF-CATALOG] Ingested {snap_cnt} IMF country surveillance profiles "
                    f"({s_cnt} slices) into {args.live_db}"
                )
            if args.report_file:
                if not args.report_country or not args.report_date:
                    parser.error("--report-country and --report-date are required with --report-file")
                r_slices = ingest_imf_report_file(
                    live_store,
                    args.report_file,
                    jurisdiction_code_or_name=args.report_country,
                    source_id=args.report_source_id,
                    report_label=args.report_label,
                    pub_date=args.report_date,
                    canonical_url=args.report_url,
                )
                print(
                    f"[IMF-CATALOG] Sliced {r_slices} evidence windows from {args.report_file} into {args.live_db}"
                )


if __name__ == "__main__":
    main()
