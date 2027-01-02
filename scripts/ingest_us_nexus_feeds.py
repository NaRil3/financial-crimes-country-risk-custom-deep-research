#!/usr/bin/env python3
"""
Single-Pass `robots.txt`-Compliant US-Nexus Feed Ingester (`US-FINCEN-ADV` & `US-OFAC` — `UD-018`).

Reads cataloged sitemap URLs from `AuthorityLedgerStore` (or harvests `www.fincen.gov` and
`ofac.treasury.gov` single-pass if the catalog is empty), snapshots FinCEN Advisories/Alerts/311
orders and OFAC Sanctions Program hubs via `CrawlbergKreuzbergExtractor`, and populates
`live_evidence.db` with multi-jurisdiction ISO tags.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.ingestion.live_store import LiveEvidenceStore
from fincrime_research.ingestion.us_nexus import (
    ingest_us_nexus_entries,
    select_fincen_priority_urls,
    select_ofac_program_urls,
)
from fincrime_research.ledger import AuthorityLedgerStore, SitemapHarvester, seed_v03_ledger


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(
        description="Ingest FinCEN Advisories/Alerts/311 and OFAC Sanctions Program hubs into live_evidence.db"
    )
    parser.add_argument(
        "--ledger-db",
        default=str(settings.authority_ledger_db_path),
        help="Path to AuthorityLedgerStore SQLite DB with harvested sitemaps",
    )
    parser.add_argument(
        "--live-db",
        default=str(settings.live_evidence_db_path),
        help="Target live_evidence.db path (default: LIVE_EVIDENCE_DB_PATH)",
    )
    parser.add_argument(
        "--max-fincen",
        type=int,
        default=35,
        help="Maximum recent FinCEN Advisories/Alerts/311 pages to snapshot (default: 35)",
    )
    parser.add_argument(
        "--max-ofac",
        type=int,
        default=40,
        help="Maximum OFAC Sanctions Program hub pages to snapshot (default: 40)",
    )
    parser.add_argument(
        "--min-year",
        type=int,
        default=2021,
        help="Minimum publication year for FinCEN advisories/alerts (default: 2021)",
    )
    args = parser.parse_args()

    with AuthorityLedgerStore(args.ledger_db) as ledger:
        seed_v03_ledger(ledger)
        fincen_all = ledger.query_catalog_urls(source_ids=["US-FINCEN-ADV"])
        ofac_all = ledger.query_catalog_urls(source_ids=["US-OFAC"])

        if not fincen_all or not ofac_all:
            harvester = SitemapHarvester(ledger)
            sources_by_id = {s.source_id: s for s in ledger.list_sources()}
            if not fincen_all:
                harvester.harvest_domain(sources_by_id["US-FINCEN-ADV"], "www.fincen.gov")
                fincen_all = ledger.query_catalog_urls(source_ids=["US-FINCEN-ADV"])
            if not ofac_all:
                harvester.harvest_domain(sources_by_id["US-OFAC"], "ofac.treasury.gov")
                ofac_all = ledger.query_catalog_urls(source_ids=["US-OFAC"])

        selected_fincen = select_fincen_priority_urls(
            fincen_all,
            min_year=args.min_year,
            max_urls=args.max_fincen,
        )
        selected_ofac = select_ofac_program_urls(
            ofac_all,
            max_urls=args.max_ofac,
        )

    with LiveEvidenceStore(args.live_db) as live_store:
        summary = ingest_us_nexus_entries(
            live_store,
            fincen_entries=selected_fincen,
            ofac_entries=selected_ofac,
        )
        print(
            f"US-Nexus ingestion complete -> "
            f"FinCEN: {summary.fincen_snapshots_fetched} snapshots / {summary.fincen_slices_saved} slices; "
            f"OFAC: {summary.ofac_snapshots_fetched} snapshots / {summary.ofac_slices_saved} slices; "
            f"Distinct ISO jurisdictions tagged: {summary.distinct_jurisdictions_tagged} "
            f"({args.live_db})"
        )


if __name__ == "__main__":
    main()
