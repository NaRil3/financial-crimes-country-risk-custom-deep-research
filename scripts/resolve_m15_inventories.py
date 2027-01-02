#!/usr/bin/env python3
"""
CLI resolver for Milestone M15 (`UD-028`):
  1. Harvests/seeds official FATF High-Risk & Increased Monitoring ('Black/Grey List') status
     (`data/seeders/fatf_monitoring_status.json` -> `LiveEvidenceStore`).
  2. Harvests/seeds CC0 IOSCO & national securities/VASP regulators (`IOSCO-DIRECTORY`)
     (`data/seeders/iosco_securities_regulators.json` -> `AuthorityLedgerStore`).
  3. Harvests `robots.txt`-compliant `OXPECKERS` XML sitemaps and `GITOC-REP` RSS feeds into
     `AuthorityLedgerStore` + `data/seeders/investigative_feeds_catalog.json`.
  4. Synchronizes `manual_inventory_queue.resolved = 1` in SQLite across resolved sources.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.ingestion.live_store import LiveEvidenceStore
from fincrime_research.ledger.fatf_monitoring import (
    fetch_fatf_monitoring_catalog,
    ingest_fatf_monitoring_snapshots,
    load_fatf_monitoring_snapshot_json,
    save_fatf_monitoring_snapshot_json,
)
from fincrime_research.ledger.harvester import SitemapHarvester
from fincrime_research.ledger.iosco_and_feeds import (
    fetch_wikidata_iosco_securities_regulators,
    harvest_rss_feed_urls,
    save_investigative_feeds_snapshot_json,
    save_iosco_securities_snapshot_json,
    seed_investigative_feeds_snapshot,
    seed_iosco_securities_snapshot,
)
from fincrime_research.ledger.seed_v03 import LEDGER_SOURCES_V03, seed_v03_ledger
from fincrime_research.ledger.store import AuthorityLedgerStore

_RESOLVED_QUEUE_SOURCES: tuple[tuple[str, str | None, str], ...] = (
    ("GITOC-OCI", "ocindex.net", "Resolved: 193 country routes + PDFs + XLSX seeded (ocindex.py)"),
    ("BASEL-AML", "index.baselgovernance.org", "Resolved: deterministic Public PDF + CSV/XLSX loaders (LD-017)"),
    ("OECD-WGB", "oecd.org", "Resolved: 266 Phase 1-4 evaluations cataloged via Crossref 10.1787 CC0"),
    ("IMF-A4", "elibrary.imf.org", "Resolved: 814 IMF-A4 & IMF-FSAP-BCP reports + CC0 abstracts via Crossref 10.5089"),
    ("IMF-A4", "imf.org", "Resolved: elibrary.imf.org report URLs + imf.org/en/Countries/<ISO3> hubs seeded"),
    ("UN-SANCTIONS", "scsanctions.un.org", "Resolved: official UN Consolidated XML feed ingested (official_feeds.py)"),
    ("EU-SANCTIONS", "sanctionsmap.eu", "Resolved: official EU Sanctions Map /api/v1/regime feed ingested"),
    ("GITOC-REP", "globalinitiative.net", "Resolved: globalinitiative.net RSS 2.0 XML feed harvested cleanly"),
)


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
    seed_dir = REPO_ROOT / "data" / "seeders"

    parser = argparse.ArgumentParser(description="Harvest and seed M15 FATF lists, IOSCO regulators, and feeds")
    parser.add_argument(
        "--fetch-online",
        action="store_true",
        help="Fetch live HM Treasury FATF lists, Wikidata CC0 IOSCO regulators, Oxpeckers sitemaps & GI-TOC RSS",
    )
    parser.add_argument(
        "--ledger-db",
        default=str(settings.authority_ledger_db_path) if settings.authority_ledger_db_path else "",
        help="Optional AuthorityLedgerStore SQLite path to seed and mark resolved",
    )
    parser.add_argument(
        "--live-db",
        default=str(settings.live_evidence_db_path) if settings.live_evidence_db_path else "",
        help="Optional LiveEvidenceStore SQLite path to ingest FATF monitoring snapshots",
    )
    args = parser.parse_args()

    fatf_json = seed_dir / "fatf_monitoring_status.json"
    iosco_json = seed_dir / "iosco_securities_regulators.json"
    inv_json = seed_dir / "investigative_feeds_catalog.json"

    if args.fetch_online:
        if not fatf_json.is_file():
            fincen_urls: list[str] = []
            if args.ledger_db and Path(args.ledger_db).is_file():
                with AuthorityLedgerStore(args.ledger_db) as tmp_ledger:
                    fincen_urls = [
                        e.url
                        for e in tmp_ledger.query_catalog_urls(source_ids=("US-FINCEN-ADV",))
                        if "financial-action-task-force-identifies-jurisdictions" in e.url
                    ][:8]

            fatf_recs = fetch_fatf_monitoring_catalog(fincen_plenary_urls=fincen_urls)
            save_fatf_monitoring_snapshot_json(fatf_recs, fatf_json)
            print(f"[FATF-MON] Saved {len(fatf_recs)} jurisdiction statuses (plenary={fatf_recs[0].plenary_date}) -> {fatf_json}")

        if not iosco_json.is_file():
            iosco_regs = fetch_wikidata_iosco_securities_regulators()
            save_iosco_securities_snapshot_json(iosco_regs, iosco_json)
            print(f"[IOSCO] Saved {len(iosco_regs)} securities/financial regulators -> {iosco_json}")

        # Harvest Oxpeckers XML sitemaps + GI-TOC RSS feed
        with AuthorityLedgerStore(":memory:") as scratch_ledger:
            seed_v03_ledger(scratch_ledger)
            ox_src = [s for s in LEDGER_SOURCES_V03 if s.source_id == "OXPECKERS"][0]
            harvester = SitemapHarvester(store=scratch_ledger)
            ox_rep = harvester.harvest_domain(ox_src, "oxpeckers.org")
            ox_entries = scratch_ledger.query_catalog_urls(source_ids=("OXPECKERS",))
            print(f"[OXPECKERS] Harvested {len(ox_entries)} URLs (iso_tagged={ox_rep.iso_tagged_urls})")

        gitoc_entries = harvest_rss_feed_urls(
            source_id="GITOC-REP",
            feed_base_url="https://globalinitiative.net/feed/",
            max_pages=10,
        )
        save_investigative_feeds_snapshot_json(list(ox_entries) + gitoc_entries, inv_json)
        print(f"[GITOC-REP + OXPECKERS] Saved portable investigative catalog -> {inv_json}")

    if args.ledger_db:
        with AuthorityLedgerStore(args.ledger_db) as ledger:
            seed_v03_ledger(ledger)
            if iosco_json.is_file():
                s_sum = seed_iosco_securities_snapshot(ledger, iosco_json)
                print(f"[IOSCO] Seeded {s_sum.seeded_count} regulators into {args.ledger_db}")
            if inv_json.is_file():
                n_inv = seed_investigative_feeds_snapshot(ledger, inv_json)
                print(f"[FEEDS] Seeded {n_inv} OXPECKERS/GITOC-REP ISO leads into {args.ledger_db}")
            marked = 0
            for sid, dom, note in _RESOLVED_QUEUE_SOURCES:
                marked += ledger.mark_inventory_items_resolved(sid, domain=dom, resolution_note=note)
            print(f"[QUEUE] Marked {marked} manual_inventory_queue rows resolved=1 in {args.ledger_db}")

    if args.live_db and fatf_json.is_file():
        fatf_recs = load_fatf_monitoring_snapshot_json(fatf_json)
        with LiveEvidenceStore(args.live_db) as live_store:
            snaps, slices = ingest_fatf_monitoring_snapshots(live_store, fatf_recs)
            print(f"[FATF-MON] Ingested {snaps} snapshots ({slices} slices) into {args.live_db}")


if __name__ == "__main__":
    main()
