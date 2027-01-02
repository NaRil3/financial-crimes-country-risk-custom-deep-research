#!/usr/bin/env python3
"""
Seed Universal Authority Ledger v0.3, OC Index 193-country catalog, Egmont Group FIUs,
and BIS Member Central Banks into SQLite (`country_authorities` & `ledger_url_catalog`).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.ledger import (
    AuthorityLedgerStore,
    register_ocindex_inventory_in_store,
    seed_bis_central_bank_snapshot,
    seed_egmont_fiu_snapshot,
    seed_imf_snapshot,
    seed_investigative_feeds_snapshot,
    seed_iosco_securities_snapshot,
    seed_oecd_wgb_snapshot,
    seed_v03_ledger,
)


def main() -> None:
    settings = Settings.from_env()
    parser = argparse.ArgumentParser(
        description="Seed Authority Ledger v0.3, OC Index catalog, Egmont FIUs, and BIS Central Banks"
    )
    parser.add_argument(
        "--db",
        default=str(settings.authority_ledger_db_path),
        help="Target SQLite database path (default: AUTHORITY_LEDGER_DB_PATH)",
    )
    parser.add_argument(
        "--seeders-dir",
        default=str(REPO_ROOT / "data" / "seeders"),
        help="Directory holding provenance-stamped JSON snapshots (default: ./data/seeders)",
    )
    args = parser.parse_args()

    seed_dir = Path(args.seeders_dir)
    with AuthorityLedgerStore(args.db) as store:
        src_count = seed_v03_ledger(store)
        oci_payload = json.loads((seed_dir / "ocindex_countries.json").read_text(encoding="utf-8"))
        oci_urls = register_ocindex_inventory_in_store(store, oci_payload["countries"])

        egmont_rep = seed_egmont_fiu_snapshot(store, seed_dir / "egmont_fiu_roster.json")
        bis_rep = seed_bis_central_bank_snapshot(store, seed_dir / "bis_central_banks.json")
        iosco_json = seed_dir / "iosco_securities_regulators.json"
        iosco_rep = seed_iosco_securities_snapshot(store, iosco_json) if iosco_json.is_file() else None
        oecd_json = seed_dir / "oecd_wgb_evaluations.json"
        oecd_urls = seed_oecd_wgb_snapshot(store, oecd_json) if oecd_json.is_file() else 0
        imf_json = seed_dir / "imf_country_reports.json"
        imf_urls = seed_imf_snapshot(store, imf_json) if imf_json.is_file() else 0
        inv_json = seed_dir / "investigative_feeds_catalog.json"
        inv_urls = seed_investigative_feeds_snapshot(store, inv_json) if inv_json.is_file() else 0

        print(f"Master Ledger sources seeded: {src_count}")
        print(f"GITOC-OCI (ocindex.net) URLs cataloged: {oci_urls} (across {len(oci_payload['countries'])} countries)")
        if oecd_urls:
            print(f"OECD-WGB (Phase 1-4 evaluations) URLs cataloged: {oecd_urls}")
        if imf_urls:
            print(f"IMF-A4 / IMF-FSAP-BCP URLs cataloged: {imf_urls}")
        if inv_urls:
            print(f"OXPECKERS / GITOC-REP ISO URLs cataloged: {inv_urls}")
        print(
            f"Egmont FIUs: {egmont_rep.seeded_count}/{egmont_rep.total_rows} seeded | "
            f"{egmont_rep.escalated_count} escalated for fatf_rag.db R.29 fallback"
        )
        print(
            f"BIS Central Banks: {bis_rep.seeded_count}/{bis_rep.total_rows} seeded | "
            f"{bis_rep.escalated_count} escalated"
        )
        if iosco_rep is not None:
            print(
                f"IOSCO / Securities Regulators: {iosco_rep.seeded_count}/{iosco_rep.total_rows} seeded | "
                f"{iosco_rep.escalated_count} escalated"
            )


if __name__ == "__main__":
    main()
