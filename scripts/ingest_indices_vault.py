#!/usr/bin/env python3
"""
CLI ingester for Structured Risk & Governance Indices SQLite Vault (`indices_vault.db` — `UD-014`, `UD-018`).

Supports:
  1. GI-TOC Global Organized Crime Index `.xlsx` (`2021`, `2023`, `2025` sheets)
  2. Transparency International Corruption Perceptions Index `.xlsx` (`2012–2025` timeseries; local file or `--fetch-ti-cpi`)
  3. World Bank Worldwide Governance Indicators (`WB-WGI`) open REST v2 API (`--fetch-wb-wgi`)
  4. User-supplied licensed CSV datasets (`--tjn-fsi-csv`, `--tjn-cthi-csv`, `--basel-aml-csv`)
     respecting `UD-009` / `LD-015` commercial-license boundaries.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.ledger.harvester import urllib_single_pass_fetch
from fincrime_research.vault.indices_store import (
    IndicesVaultStore,
    RiskPolarity,
    TI_CPI_DEFAULT_XLSX_URL,
)


def _print_index_counts(store: IndicesVaultStore, index_id: str, db_path: str) -> None:
    active = store._conn.execute(
        "SELECT COUNT(*) FROM index_observations WHERE index_id = ? AND is_superseded = 0",
        (index_id,),
    ).fetchone()[0]
    superseded = store._conn.execute(
        "SELECT COUNT(*) FROM index_observations WHERE index_id = ? AND is_superseded = 1",
        (index_id,),
    ).fetchone()[0]
    print(
        f"[{index_id}] {active + superseded} total observations "
        f"({active} active, {superseded} historical/superseded) in {db_path}"
    )


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(
        description="Ingest structured risk & governance indices into indices_vault.db"
    )
    parser.add_argument(
        "--db",
        default=str(settings.indices_vault_db_path),
        help="Target SQLite path (default: INDICES_VAULT_DB_PATH)",
    )
    parser.add_argument(
        "--ocindex-xlsx",
        default="",
        help="Path to GI-TOC global_oc_index.xlsx workbook (ingests 2021, 2023, 2025 sheets)",
    )
    parser.add_argument(
        "--ti-cpi-xlsx",
        default="",
        help="Path to Transparency International CPI Results .xlsx workbook (ingests 2012-2025 timeseries)",
    )
    parser.add_argument(
        "--fetch-ti-cpi",
        action="store_true",
        help=f"Single-pass download official TI CPI workbook ({TI_CPI_DEFAULT_XLSX_URL}) and ingest",
    )
    parser.add_argument(
        "--fetch-wb-wgi",
        action="store_true",
        help="Fetch all 6 World Bank Worldwide Governance Indicators (GOV_WGI_*.EST) via REST v2",
    )
    parser.add_argument(
        "--wgi-start-year",
        type=int,
        default=2020,
        help="First vintage year to fetch from World Bank WGI API (default: 2020)",
    )
    parser.add_argument(
        "--wgi-end-year",
        type=int,
        default=2025,
        help="Last vintage year to fetch from World Bank WGI API (default: 2025)",
    )
    parser.add_argument(
        "--tjn-fsi-csv",
        default="",
        help="Path to user-supplied licensed Tax Justice Network FSI CSV (country, year, secrecy_score[, rank])",
    )
    parser.add_argument(
        "--tjn-cthi-csv",
        default="",
        help="Path to user-supplied licensed Tax Justice Network CTHI CSV (country, year, haven_score[, rank])",
    )
    parser.add_argument(
        "--basel-aml-pdf",
        default="",
        help="Path to user-downloaded Basel AML Index Public Edition PDF containing 'Scores and rankings' table",
    )
    parser.add_argument(
        "--basel-aml-csv",
        default="",
        help="Path to user-supplied Basel AML Index CSV export (Public or Expert multi-domain table)",
    )
    parser.add_argument(
        "--basel-aml-xlsx",
        default="",
        help="Path to user-supplied Basel AML Index XLSX export (Public or Expert multi-domain workbook)",
    )
    parser.add_argument(
        "--basel-aml-year",
        type=int,
        default=0,
        help="Optional vintage year override for --basel-aml-pdf / --basel-aml-csv / --basel-aml-xlsx",
    )
    args = parser.parse_args()

    with IndicesVaultStore(args.db) as store:
        if args.ocindex_xlsx:
            store.ingest_ocindex_workbook(args.ocindex_xlsx)
            _print_index_counts(store, "GITOC-OCI", args.db)

        if args.ti_cpi_xlsx:
            store.ingest_ti_cpi_workbook(args.ti_cpi_xlsx)
            _print_index_counts(store, "TI-CPI", args.db)
        elif args.fetch_ti_cpi:
            res = urllib_single_pass_fetch(TI_CPI_DEFAULT_XLSX_URL, timeout_sec=20)
            if res.status != 200 or not res.body:
                raise SystemExit(f"Failed to download TI CPI workbook: {res.error or res.status}")
            with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=True) as tmp:
                tmp.write(res.body)
                tmp.flush()
                store.ingest_ti_cpi_workbook(tmp.name, source_url=TI_CPI_DEFAULT_XLSX_URL)
            _print_index_counts(store, "TI-CPI", args.db)

        if args.fetch_wb_wgi:
            store.ingest_worldbank_wgi_api(
                start_year=args.wgi_start_year,
                end_year=args.wgi_end_year,
            )
            _print_index_counts(store, "WB-WGI", args.db)

        if args.tjn_fsi_csv:
            store.ingest_generic_tabular_index_csv(
                args.tjn_fsi_csv,
                index_id="TJN-FSI",
                source_url="https://fsi.taxjustice.net/",
                country_column="country",
                year_column="year",
                rank_column="rank",
                indicator_columns={
                    "secrecy_score": (
                        "secrecy_score",
                        "FINANCIAL_SECRECY",
                        RiskPolarity.HIGHER_IS_HIGHER_RISK,
                    )
                },
            )
            _print_index_counts(store, "TJN-FSI", args.db)

        if args.tjn_cthi_csv:
            store.ingest_generic_tabular_index_csv(
                args.tjn_cthi_csv,
                index_id="TJN-CTHI",
                source_url="https://cthi.taxjustice.net/",
                country_column="country",
                year_column="year",
                rank_column="rank",
                indicator_columns={
                    "haven_score": (
                        "haven_score",
                        "CORPORATE_TAX_HAVEN",
                        RiskPolarity.HIGHER_IS_HIGHER_RISK,
                    )
                },
            )
            _print_index_counts(store, "TJN-CTHI", args.db)

        basel_yr = args.basel_aml_year if args.basel_aml_year > 0 else None
        if args.basel_aml_pdf:
            store.ingest_basel_aml_public_pdf(args.basel_aml_pdf, vintage_year=basel_yr)
            _print_index_counts(store, "BASEL-AML", args.db)

        if args.basel_aml_csv:
            store.ingest_basel_aml_tabular(args.basel_aml_csv, vintage_year=basel_yr)
            _print_index_counts(store, "BASEL-AML", args.db)

        if args.basel_aml_xlsx:
            store.ingest_basel_aml_tabular(args.basel_aml_xlsx, vintage_year=basel_yr)
            _print_index_counts(store, "BASEL-AML", args.db)


if __name__ == "__main__":
    main()
