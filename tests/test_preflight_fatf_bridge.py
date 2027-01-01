"""Portable unit tests for FatfVaultClient and PreflightTruthResolver (`UD-006`, `UD-009`, `UD-013`)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from fincrime_research.ledger import (
    AuthorityLedgerStore,
    register_ocindex_inventory_in_store,
    resolve_jurisdiction_codes,
    seed_bis_central_bank_snapshot,
    seed_egmont_fiu_snapshot,
    seed_v03_ledger,
)
from fincrime_research.vault import FatfVaultClient, PreflightTruthResolver

REPO_ROOT = Path(__file__).resolve().parents[1]
SEEDERS_DIR = REPO_ROOT / "data" / "seeders"

SYNTHETIC_FATF_DDL = """
CREATE TABLE ratings_truth (
    jurisdiction_iso TEXT NOT NULL,
    jurisdiction_name TEXT NOT NULL,
    assessing_body TEXT NOT NULL,
    methodology_year INTEGER NOT NULL,
    metric_id TEXT NOT NULL,
    metric_type TEXT NOT NULL,
    current_rating TEXT NOT NULL,
    baseline_report_date TEXT NOT NULL,
    last_updated_report_type TEXT NOT NULL,
    last_updated_date TEXT NOT NULL,
    raw_cell_value TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (jurisdiction_iso, methodology_year, metric_id)
);

CREATE TABLE ratings_history (
    jurisdiction_iso TEXT NOT NULL,
    jurisdiction_name TEXT NOT NULL,
    methodology_year INTEGER NOT NULL,
    report_seq INTEGER NOT NULL,
    report_type TEXT NOT NULL,
    report_date TEXT NOT NULL,
    assessing_body TEXT NOT NULL,
    metric_id TEXT NOT NULL,
    metric_type TEXT NOT NULL,
    rating TEXT NOT NULL,
    raw_cell_value TEXT NOT NULL,
    report_url TEXT,
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (jurisdiction_iso, methodology_year, report_seq, metric_id)
);

CREATE TABLE corpus_sync_audit (
    jurisdiction_iso TEXT NOT NULL,
    methodology_year INTEGER NOT NULL,
    metric_id TEXT NOT NULL,
    truth_rating TEXT NOT NULL,
    truth_latest_date TEXT NOT NULL,
    latest_pdf_doc_id TEXT,
    latest_pdf_rating TEXT,
    latest_pdf_date TEXT,
    sync_status TEXT NOT NULL,
    PRIMARY KEY (jurisdiction_iso, methodology_year, metric_id)
);

CREATE TABLE chunks (
    chunk_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    doc_sha256 TEXT NOT NULL,
    jurisdiction_iso TEXT NOT NULL,
    assessing_body TEXT NOT NULL,
    report_type TEXT NOT NULL,
    methodology_year INTEGER NOT NULL,
    publication_date TEXT NOT NULL,
    section_category TEXT NOT NULL,
    primary_metric TEXT NOT NULL,
    sub_criterion TEXT,
    page_start INTEGER NOT NULL,
    page_end INTEGER NOT NULL,
    prev_chunk_id TEXT,
    next_chunk_id TEXT,
    conclusion_chunk_id TEXT,
    supersedes_chunk_id TEXT,
    is_superseded INTEGER NOT NULL DEFAULT 0,
    micro_header TEXT NOT NULL,
    raw_body TEXT NOT NULL
);

CREATE VIRTUAL TABLE chunks_fts USING fts5(
    chunk_id UNINDEXED,
    raw_body,
    content='chunks',
    content_rowid='rowid'
);
"""


@pytest.fixture()
def synthetic_fatf_db(tmp_path: Path) -> Path:
    db_file = tmp_path / "synthetic_fatf.db"
    conn = sqlite3.connect(str(db_file))
    with conn:
        conn.executescript(SYNTHETIC_FATF_DDL)
        # Dual-round USA test data (C-06 trap: 2013 round has R.24 = LC, 2022 round has R.24 = C)
        conn.execute(
            """
            INSERT INTO ratings_truth VALUES
            ('USA', 'United States', 'FATF', 2013, 'R.24', 'TECH_COMPLIANCE', 'LC',
             '2016-12-01', 'MER+FUR', '2024-03-01', 'LC', '2027-01-01T00:00:00Z'),
            ('USA', 'United States', 'FATF', 2022, 'R.24', 'TECH_COMPLIANCE', 'C',
             '2026-12-01', 'MER', '2026-12-01', 'C', '2027-01-01T00:00:00Z'),
            ('USA', 'United States', 'FATF', 2022, 'R.15', 'TECH_COMPLIANCE', 'LC',
             '2026-12-01', 'MER+FUR', '2026-12-15', 'LC', '2027-01-01T00:00:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO corpus_sync_audit VALUES
            ('USA', 2013, 'R.24', 'LC', '2024-03-01', 'USA_2024_FUR', 'LC', '2024-03-01', 'IN_SYNC'),
            ('USA', 2022, 'R.24', 'C', '2026-12-01', 'USA_2026_MER', 'C', '2026-12-01', 'IN_SYNC'),
            ('USA', 2022, 'R.15', 'LC', '2026-12-15', 'USA_2026_MER', 'PC', '2026-12-01', 'MISSING_FOLLOWUP_PDF')
            """
        )
        conn.execute(
            """
            INSERT INTO ratings_history VALUES
            ('USA', 'United States', 2022, 0, 'MER', '2026-12-01', 'FATF', 'R.24', 'TECH_COMPLIANCE',
             'C', 'C', 'https://www.fatf-gafi.org/usa-2026', '2027-01-01T00:00:00Z')
            """
        )
        # Chunks: 1 stale 2013 active chunk (trap!) + 3 stitched 2022 chunks + 1 superseded chunk
        chunks = [
            (
                "USA_2024_FUR_R24_001", "USA_2024_FUR", "sha1", "USA", "FATF", "FUR", 2013,
                "2024-03-01", "tech_compliance", "R.24", "Criterion 24.1", 10, 10,
                None, None, None, None, 0,
                "[USA | FUR 2024 | R.24]", "4th-round 2013 methodology chunk that MUST NOT bleed into 2022.",
            ),
            (
                "USA_2025_DRAFT_R24_OLD", "USA_2025_OLD", "sha0", "USA", "FATF", "MER", 2022,
                "2025-01-01", "tech_compliance", "R.24", "Criterion 24.2", 40, 40,
                None, None, None, None, 1,
                "[USA | OLD]", "Superseded prior text.",
            ),
            (
                "USA_2026_MER_R24_001", "USA_2026_MER", "sha2", "USA", "FATF", "MER", 2022,
                "2026-12-01", "tech_compliance", "R.24", "Criterion 24.2", 50, 51,
                None, "USA_2026_MER_R24_002", "USA_2026_MER_R24_CONC", "USA_2025_DRAFT_R24_OLD", 0,
                "[USA | MER 2026 | R.24 | Criterion 24.2]", "FinCEN BOI registry is operational.",
            ),
            (
                "USA_2026_MER_R24_002", "USA_2026_MER", "sha2", "USA", "FATF", "MER", 2022,
                "2026-12-01", "tech_compliance", "R.24", "Criterion 24.3", 51, 52,
                "USA_2026_MER_R24_001", None, "USA_2026_MER_R24_CONC", None, 0,
                "[USA | MER 2026 | R.24 | Criterion 24.3]", "Basic company registry access confirmed.",
            ),
            (
                "USA_2026_MER_R24_CONC", "USA_2026_MER", "sha2", "USA", "FATF", "MER", 2022,
                "2026-12-01", "tech_compliance", "R.24", "Weighting and Conclusion", 58, 58,
                None, None, None, None, 0,
                "[USA | MER 2026 | R.24 | Weighting and Conclusion]", "Recommendation 24 is rated Compliant.",
            ),
        ]
        conn.executemany(
            "INSERT INTO chunks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            chunks,
        )
        conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")
    conn.close()
    return db_file


def test_bidirectional_iso_crosswalk_covers_territories_and_subdivisions():
    assert resolve_jurisdiction_codes("MLT") == ("MT", "MT", "MLT")
    assert resolve_jurisdiction_codes("Malta") == ("MT", "MT", "MLT")
    assert resolve_jurisdiction_codes("COK") == ("CK", "CK", "COK")
    assert resolve_jurisdiction_codes("AIA") == ("AI", "AI", "AIA")
    assert resolve_jurisdiction_codes("MSR") == ("MS", "MS", "MSR")
    assert resolve_jurisdiction_codes("NIU") == ("NU", "NU", "NIU")
    # Subdivision retains AE-DU while linking to parent ARE for national FATF ratings
    assert resolve_jurisdiction_codes("AE-DU") == ("AE-DU", "AE", "ARE")
    assert resolve_jurisdiction_codes("Dubai") == ("AE-DU", "AE", "ARE")


def test_fatf_vault_enforces_read_only_mode(synthetic_fatf_db: Path):
    with FatfVaultClient(synthetic_fatf_db, read_only=True) as vault:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            vault._conn.execute("DELETE FROM ratings_truth")


def test_c06_dual_round_isolation_and_stitched_graph_packet(synthetic_fatf_db: Path):
    with FatfVaultClient(synthetic_fatf_db, read_only=True) as vault:
        assert vault.list_methodology_years("USA") == (2013, 2022)
        assert vault.resolve_active_methodology_year("USA") == 2022

        pkt = vault.fetch_stitched_evidence_packet(
            "USA",
            "r24",
            sub_criterion_filter="Criterion 24.2",
            max_primary_chunks=1,
        )
        assert pkt.truth is not None
        assert pkt.truth.methodology_year == 2022
        assert pkt.truth.current_rating == "C"
        assert not pkt.requires_live_web_delta

        # Must contain primary + next_chunk_id neighbor + conclusion_chunk_id, and NO 2013 chunk!
        ev_ids = [c.evidence_id for c in pkt.chunks]
        assert ev_ids == [
            "EV-FATF-USA_2026_MER_R24_001",
            "EV-FATF-USA_2026_MER_R24_002",
            "EV-FATF-USA_2026_MER_R24_CONC",
        ]
        assert pkt.chunks[0].superseded_lineage_ids == ("USA_2025_DRAFT_R24_OLD",)
        assert pkt.chunks[1].is_neighbor_expansion is True
        assert pkt.chunks[2].is_conclusion_anchor is True

        # Metric with MISSING_FOLLOWUP_PDF deterministically triggers requires_live_web_delta
        r15_pkt = vault.fetch_stitched_evidence_packet("USA", "R.15")
        assert r15_pkt.requires_live_web_delta is True


def test_preflight_truth_resolver_joins_ledger_authorities_and_fatf_truth(synthetic_fatf_db: Path):
    with AuthorityLedgerStore(":memory:") as store, FatfVaultClient(
        synthetic_fatf_db, read_only=True
    ) as vault:
        seed_v03_ledger(store)
        register_ocindex_inventory_in_store(store, ["United States"])
        seed_egmont_fiu_snapshot(store, SEEDERS_DIR / "egmont_fiu_roster.json")
        seed_bis_central_bank_snapshot(store, SEEDERS_DIR / "bis_central_banks.json")

        resolver = PreflightTruthResolver(ledger_store=store, fatf_vault=vault)
        dossier = resolver.build_country_dossier("US-DE", min_pub_date="2024-01-01")

        # Subdivision US-DE inherits parent US / USA national FIU (FinCEN), Fed, OC Index, and 2022 FATF truth
        assert dossier.canonical_iso2 == "US-DE"
        assert dossier.parent_iso2 == "US"
        assert dossier.iso3 == "USA"
        assert dossier.active_methodology_year == 2022
        assert dossier.ratings_by_metric["R.24"].current_rating == "C"
        assert dossier.metrics_requiring_web_delta == ("R.15",)
        assert dossier.domestic_fius[0].domain == "fincen.gov"
        assert dossier.domestic_central_banks[0].domain == "federalreserve.gov"
        assert any("ocindex.net/country/united-states" in u.url for u in dossier.catalog_leads)
