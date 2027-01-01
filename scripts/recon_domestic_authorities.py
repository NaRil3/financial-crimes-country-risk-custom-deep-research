#!/usr/bin/env python3
"""
Single-pass `robots.txt` & XML Sitemap Recon CLI for Seeded Domestic Authorities (`UD-012`, Milestone M2).

Runs `SitemapHarvester` across domestic FIU, Central Bank, UBO Registry, and VASP regulator
domains stored in `country_authorities` (with zero retries, escalating non-machine-readable
portals directly into `manual_inventory_queue`).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.ledger import (
    AuthorityLedgerStore,
    SitemapHarvester,
    bootstrap_authorities_from_fatf_vault,
    seed_bis_central_bank_snapshot,
    seed_egmont_fiu_snapshot,
    seed_v03_ledger,
)
from fincrime_research.models import (
    AuthorityTier,
    IngestionMode,
    JurisdictionLens,
    LedgerSource,
    SlotClass,
    SupersessionRule,
)
from fincrime_research.vault import FatfVaultClient


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(
        description="Single-pass robots.txt & sitemap recon across seeded domestic country_authorities"
    )
    parser.add_argument(
        "--db",
        default=str(settings.authority_ledger_db_path),
        help="Authority Ledger SQLite DB path",
    )
    parser.add_argument(
        "--fatf-db",
        default=str(settings.fatf_rag_db_path) if settings.fatf_rag_db_path else "",
        help="Optional fatf_rag.db path to bootstrap missing R.29/R.26/R.24/R.15 authorities first",
    )
    parser.add_argument(
        "--iso",
        default="",
        help="Comma-separated ISO-2 filter (e.g., 'MT,PA,SG'); empty scans up to --limit authorities",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=25,
        help="Maximum domestic domains to probe in this pass (default: 25)",
    )
    args = parser.parse_args()

    seed_dir = REPO_ROOT / "data" / "seeders"
    iso_filter = [x.strip().upper() for x in args.iso.split(",") if x.strip()]

    with AuthorityLedgerStore(args.db) as store:
        seed_v03_ledger(store)
        seed_egmont_fiu_snapshot(store, seed_dir / "egmont_fiu_roster.json")
        seed_bis_central_bank_snapshot(store, seed_dir / "bis_central_banks.json")

        if args.fatf_db:
            with FatfVaultClient(args.fatf_db, read_only=True) as vault:
                boot_cnt = bootstrap_authorities_from_fatf_vault(store, vault)
                print(f"Bootstrapped {boot_cnt} additional domestic authorities from fatf_rag.db")

        where_sql = ""
        params: list[object] = []
        if iso_filter:
            ph = ",".join("?" for _ in iso_filter)
            where_sql = f"WHERE jurisdiction_iso IN ({ph})"
            params.extend(iso_filter)

        sql = f"""
            SELECT authority_id, jurisdiction_iso, role, agency_name, domain, vouched_by_source_id
            FROM country_authorities
            {where_sql}
            ORDER BY jurisdiction_iso ASC, role ASC
            LIMIT ?
            """  # nosec B608 - only '?' placeholders interpolated; values bound via params
        rows = store._conn.execute(sql, [*params, args.limit]).fetchall()

        harvester = SitemapHarvester(store, max_child_sitemaps=5)
        print(f"{'AUTH_ID':<14} | {'ISO':<4} | {'DOMAIN':<28} | {'INDEXED':<7} | RESULT")
        print("-" * 92)
        for r in rows:
            voucher_id = r["vouched_by_source_id"] or "EGMONT-ROSTER"
            synthetic_src = LedgerSource(
                source_id=voucher_id,
                name=r["agency_name"],
                tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                domains=(r["domain"],),
                ingestion_mode=IngestionMode.SITEMAP_DELTA,
                supersession_rule=SupersessionRule.ANNUAL_VINTAGE,
                lens=JurisdictionLens.DOMESTIC_PRIMARY,
                allowed_slot_classes=frozenset({SlotClass.SUPERVISORY_EFFECTIVENESS}),
                country_keyed="THEMATIC_CROSS_COUNTRY",
            )
            rep = harvester.harvest_domain(synthetic_src, r["domain"])
            status = (
                f"{rep.escalation_reason.value} -> {rep.escalation_route.value}"
                if rep.escalated and rep.escalation_reason and rep.escalation_route
                else "OK (MACHINE_READABLE)"
            )
            print(
                f"{r['authority_id']:<14} | {r['jurisdiction_iso']:<4} | "
                f"{r['domain']:<28} | {rep.urls_indexed:<7} | {status}"
            )


if __name__ == "__main__":
    main()
