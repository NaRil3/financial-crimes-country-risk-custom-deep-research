#!/usr/bin/env python3
"""
CLI ingester for the Structured Risk & Governance Indices SQLite Vault (`indices_vault.db` — `UD-014`).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.vault import IndicesVaultStore


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(
        description="Ingest structured risk indices into indices_vault.db with vintage supersession"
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
    args = parser.parse_args()

    with IndicesVaultStore(args.db) as store:
        if args.ocindex_xlsx:
            total = store.ingest_ocindex_workbook(args.ocindex_xlsx)
            active = store._conn.execute(
                "SELECT COUNT(*) FROM index_observations WHERE index_id='GITOC-OCI' AND is_superseded=0"
            ).fetchone()[0]
            superseded = store._conn.execute(
                "SELECT COUNT(*) FROM index_observations WHERE index_id='GITOC-OCI' AND is_superseded=1"
            ).fetchone()[0]
            print(
                f"Ingested GITOC-OCI workbook -> {total} cell-anchored observations "
                f"({active} active, {superseded} historical/superseded) in {args.db}"
            )


if __name__ == "__main__":
    main()
