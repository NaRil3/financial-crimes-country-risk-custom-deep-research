"""Unit tests for Milestone M2: Chain-of-trust domestic authority bootstrap from `fatf_rag.db`."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fincrime_research.ledger import (
    AuthorityLedgerStore,
    bootstrap_authorities_from_fatf_vault,
    seed_egmont_fiu_snapshot,
    seed_v03_ledger,
)
from fincrime_research.models import CountryAuthorityRole
from fincrime_research.vault import FatfVaultClient

REPO_ROOT = Path(__file__).resolve().parents[1]
SEEDERS_DIR = REPO_ROOT / "data" / "seeders"


def test_fatf_bootstrap_backfills_missing_egmont_fiu_and_ubo_registry_without_overwriting(
    tmp_path: Path,
):
    db_path = tmp_path / "mini_fatf.db"
    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.executescript(
            """
            CREATE TABLE ratings_truth (
                jurisdiction_iso TEXT NOT NULL,
                methodology_year INTEGER NOT NULL
            );
            CREATE TABLE chunks (
                chunk_id TEXT PRIMARY KEY,
                jurisdiction_iso TEXT NOT NULL,
                primary_metric TEXT NOT NULL,
                methodology_year INTEGER NOT NULL,
                publication_date TEXT NOT NULL,
                page_start INTEGER NOT NULL,
                is_superseded INTEGER NOT NULL,
                raw_body TEXT NOT NULL
            );
            INSERT INTO ratings_truth VALUES ('GEO', 2013), ('MLT', 2013);
            INSERT INTO chunks VALUES
            ('GEO_2024_FUR_R29_001', 'GEO', 'R.29', 2013, '2024-05-01', 12, 0,
             'The Financial Monitoring Service of Georgia publishes guidance at https://www.fms.gov.ge/en/reports and cites https://www.fatf-gafi.org/test.'),
            ('MLT_2021_FUR_R24_002', 'MLT', 'R.24', 2013, '2021-08-01', 8, 0,
             'The Malta Business Registry maintains the BO register at https://mbr.mt/bo-portal/.'),
            ('MLT_2019_MER_R29_001', 'MLT', 'R.29', 2013, '2019-07-01', 50, 0,
             'Alternative URL https://old-fiau.gov.mt/ should NOT overwrite Egmont fiaumalta.org.');
            """
        )
    conn.close()

    with AuthorityLedgerStore(":memory:") as store, FatfVaultClient(db_path, read_only=True) as vault:
        seed_v03_ledger(store)
        seed_egmont_fiu_snapshot(store, SEEDERS_DIR / "egmont_fiu_roster.json")

        # Before bootstrap: Georgia ('GE') had no valid FIU due to Egmont's broken self-link
        assert store.query_country_authorities("GE", role=CountryAuthorityRole.NATIONAL_FIU) == []

        added = bootstrap_authorities_from_fatf_vault(store, vault, iso3_filter=["GEO", "MLT"])
        assert added == 2  # GE NATIONAL_FIU + MT UBO_COMPANY_REGISTRY

        ge_fiu = store.query_country_authorities("GE", role=CountryAuthorityRole.NATIONAL_FIU)
        assert len(ge_fiu) == 1
        assert ge_fiu[0].domain == "fms.gov.ge"
        assert ge_fiu[0].vouched_by_source_id == "FATF-MER-FUR"
        assert ge_fiu[0].vouched_evidence_ref == "EV-FATF-GEO_2024_FUR_R29_001"

        mt_ubo = store.query_country_authorities("MT", role=CountryAuthorityRole.UBO_COMPANY_REGISTRY)
        assert len(mt_ubo) == 1
        assert mt_ubo[0].domain == "mbr.mt"

        # Existing Egmont FIU for Malta ('fiaumalta.org') was NOT overwritten
        mt_fiu = store.query_country_authorities("MT", role=CountryAuthorityRole.NATIONAL_FIU)
        assert mt_fiu[0].domain == "fiaumalta.org"
