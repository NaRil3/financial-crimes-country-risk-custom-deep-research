#!/usr/bin/env python3
"""
CLI ingester for Multilateral Sanctions & Official REST/XML/CSV Feeds (`UD-020`, Milestone M8):
  - `UN-SANCTIONS` (`scsanctions.un.org/resources/xml/en/consolidated.xml`)
  - `EU-SANCTIONS` (`www.sanctionsmap.eu/api/v1/regime`)
  - `UK-OFSI` (`sanctionslist.fcdo.gov.uk/docs/UK-Sanctions-List.csv`)
  - `WB-CORE` (`search.worldbank.org/api/v3/wds` Documents & Reports API)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.ingestion.live_store import LiveEvidenceStore
from fincrime_research.ingestion.official_feeds import (
    EU_SANCTIONSMAP_REGIME_API_URL,
    UK_SANCTIONS_LIST_CSV_URL,
    UN_CONSOLIDATED_XML_URL,
    fetch_and_ingest_worldbank_wds_for_countries,
    ingest_eu_sanctions_regimes_bytes,
    ingest_uk_sanctions_list_csv_bytes,
    ingest_un_consolidated_xml_bytes,
)
from fincrime_research.ledger.harvester import urllib_single_pass_fetch


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(
        description="Ingest UN, EU, and UK official sanctions feeds and World Bank WDS v3 diagnostics into live_evidence.db"
    )
    parser.add_argument(
        "--live-db",
        default=str(settings.live_evidence_db_path),
        help="Target live_evidence.db path (default: LIVE_EVIDENCE_DB_PATH)",
    )
    parser.add_argument("--un-xml", default="", help="Local path to UN consolidated.xml")
    parser.add_argument("--fetch-un", action="store_true", help="Fetch UN consolidated.xml live")
    parser.add_argument("--eu-json", default="", help="Local path to EU Sanctions Map regime JSON")
    parser.add_argument("--fetch-eu", action="store_true", help="Fetch EU Sanctions Map regime JSON live")
    parser.add_argument("--uk-csv", default="", help="Local path to UK-Sanctions-List.csv")
    parser.add_argument("--fetch-uk", action="store_true", help="Fetch UK-Sanctions-List.csv live")
    parser.add_argument(
        "--wb-countries",
        default="",
        help="Comma-separated country names for World Bank WDS v3 FSAP/AML diagnostic fetch (e.g. 'Panama,Mexico,Malta')",
    )
    args = parser.parse_args()

    with LiveEvidenceStore(args.live_db) as store:
        if args.un_xml:
            un_c, un_s = ingest_un_consolidated_xml_bytes(store, Path(args.un_xml).read_bytes())
            print(f"[UN-SANCTIONS] {un_c} countries / {un_s} slices saved to {args.live_db}")
        elif args.fetch_un:
            res = urllib_single_pass_fetch(UN_CONSOLIDATED_XML_URL, timeout_sec=30, max_bytes=25_000_000)
            if res.status != 200 or not res.body:
                raise SystemExit(f"UN XML fetch failed: {res.error or res.status}")
            un_c, un_s = ingest_un_consolidated_xml_bytes(store, res.body)
            print(f"[UN-SANCTIONS] {un_c} countries / {un_s} slices saved to {args.live_db}")

        if args.eu_json:
            eu_c, eu_s = ingest_eu_sanctions_regimes_bytes(store, Path(args.eu_json).read_bytes())
            print(f"[EU-SANCTIONS] {eu_c} countries / {eu_s} slices saved to {args.live_db}")
        elif args.fetch_eu:
            res = urllib_single_pass_fetch(EU_SANCTIONSMAP_REGIME_API_URL, timeout_sec=25, max_bytes=5_000_000)
            if res.status != 200 or not res.body:
                raise SystemExit(f"EU Sanctions Map fetch failed: {res.error or res.status}")
            eu_c, eu_s = ingest_eu_sanctions_regimes_bytes(store, res.body)
            print(f"[EU-SANCTIONS] {eu_c} countries / {eu_s} slices saved to {args.live_db}")

        if args.uk_csv:
            uk_c, uk_s = ingest_uk_sanctions_list_csv_bytes(store, Path(args.uk_csv).read_bytes())
            print(f"[UK-OFSI] {uk_c} countries / {uk_s} slices saved to {args.live_db}")
        elif args.fetch_uk:
            res = urllib_single_pass_fetch(UK_SANCTIONS_LIST_CSV_URL, timeout_sec=45, max_bytes=130_000_000)
            if res.status != 200 or not res.body:
                raise SystemExit(f"UK Sanctions List CSV fetch failed: {res.error or res.status}")
            uk_c, uk_s = ingest_uk_sanctions_list_csv_bytes(store, res.body)
            print(f"[UK-OFSI] {uk_c} countries / {uk_s} slices saved to {args.live_db}")

        if args.wb_countries:
            c_list = [c.strip() for c in args.wb_countries.split(",") if c.strip()]
            wb_s = fetch_and_ingest_worldbank_wds_for_countries(store, c_list)
            print(f"[WB-CORE] {wb_s} diagnostic slices saved across {len(c_list)} countries to {args.live_db}")


if __name__ == "__main__":
    main()
