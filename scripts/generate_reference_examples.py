#!/usr/bin/env python3
"""
Clean-Room Reference Dossier, Run-to-Run Delta & Portfolio Benchmark Generator (`UD-009`, `UD-032`, M19).

Generates the published reference deliverables under `examples/` across four contrasting
compliance profiles (`PA` Panama, `MT` Malta, `MX` Mexico, `IR` Iran) while enforcing a strict
Apache-2.0 commercial clean-room staging filter:
  1. `indices_vault.db` staging: copies ONLY `WB-WGI` (World Bank `CC BY 4.0`), excluding
     `BASEL-AML` (`CC BY-NC-ND 4.0`), `GITOC-OCI` (`CC BY-NC-SA 4.0`), `TI-CPI` (`CC BY-ND 4.0`),
     and `TJN-FSI`.
  2. `live_evidence.db` staging: copies ONLY `Public Domain`, `CC0-1.0`, `CC BY 4.0`, `OGL-UK-3.0`,
     and official UN sanctions feeds (`FATF-MER-FUR` Plenary status, `IMF-A4`, `IMF-FSAP-BCP`,
     `OECD-WGB`, `WB-CORE`, `UN-SANCTIONS`, `US-OFAC`, `US-FINCEN-ADV`, `EU-SANCTIONS`, `UK-OFSI`).
  3. `fatf_rag.db` staging: copies ONLY factual Consolidated Assessment Ratings tables
     (`ratings_truth`, `ratings_history`, `corpus_sync_audit`) with an empty `chunks` table so
     `R.1–R.40` and `IO.1–IO.11` slots resolve deterministically via `EV-FATF-TRUTH-*` with zero
     copyrighted book prose copied into Git.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.ingestion import LiveEvidenceStore
from fincrime_research.ledger import (
    AuthorityLedgerStore,
    ingest_fatf_monitoring_snapshots,
    ingest_imf_catalog_snapshots,
    ingest_oecd_wgb_catalog_snapshots,
    load_fatf_monitoring_snapshot_json,
    load_imf_snapshot_json,
    load_oecd_wgb_snapshot_json,
    register_ocindex_inventory_in_store,
    seed_bis_central_bank_snapshot,
    seed_egmont_fiu_snapshot,
    seed_imf_snapshot,
    seed_iosco_securities_snapshot,
    seed_oecd_wgb_snapshot,
    seed_v03_ledger,
)
from fincrime_research.models import LlmExecutionMode
from fincrime_research.orchestrator import SectionResearchOrchestrator, build_llm_components
from fincrime_research.specs import load_taxonomy_specs
from fincrime_research.validation import (
    AuditBundleSnapshot,
    AuditSpineStore,
    benchmark_audit_bundles,
    build_audit_bundle_from_dossier,
    compile_country_dossier,
    diff_audit_bundles,
    export_audit_bundle_json,
)
from fincrime_research.vault import (
    FatfVaultClient,
    IndicesVaultStore,
    PreflightTruthResolver,
)

CLEANROOM_INDEX_IDS: frozenset[str] = frozenset({"WB-WGI"})
CLEANROOM_LIVE_SOURCE_IDS: frozenset[str] = frozenset(
    {
        "FATF-MER-FUR",
        "IMF-A4",
        "IMF-FSAP-BCP",
        "OECD-WGB",
        "WB-CORE",
        "UN-SANCTIONS",
        "US-OFAC",
        "US-FINCEN-ADV",
        "EU-SANCTIONS",
        "UK-OFSI",
    }
)
SHOWCASE_BASKET: tuple[tuple[str, str, str], ...] = (
    ("PA", "PAN", "panama_pa"),
    ("MT", "MLT", "malta_mt"),
    ("MX", "MEX", "mexico_mx"),
    ("IR", "IRN", "iran_ir"),
)


def _stage_cleanroom_fatf_truth_db(src_fatf_db: Path, dst_fatf_db: Path, iso3_codes: tuple[str, ...]) -> None:
    """Copy factual `ratings_truth`, `ratings_history`, and `corpus_sync_audit` without prose `chunks`."""
    src_uri = f"file:{src_fatf_db.resolve().as_posix()}?mode=ro"
    src_conn = sqlite3.connect(src_uri, uri=True)
    dst_conn = sqlite3.connect(str(dst_fatf_db))
    try:
        for tbl in ("ratings_truth", "ratings_history", "corpus_sync_audit"):
            ddl_row = src_conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
            ).fetchone()
            if ddl_row and ddl_row[0]:
                dst_conn.execute(ddl_row[0])
                placeholders = ",".join("?" for _ in iso3_codes)
                rows = src_conn.execute(
                    f"SELECT * FROM {tbl} WHERE jurisdiction_iso IN ({placeholders})",  # nosec B608
                    iso3_codes,
                ).fetchall()
                if rows:
                    col_placeholders = ",".join("?" for _ in rows[0])
                    dst_conn.executemany(
                        f"INSERT INTO {tbl} VALUES ({col_placeholders})",  # nosec B608
                        rows,
                    )
        dst_conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS chunks (
                chunk_id TEXT PRIMARY KEY,
                doc_id TEXT,
                jurisdiction_iso TEXT,
                assessing_body TEXT,
                report_type TEXT,
                methodology_year INTEGER,
                publication_date TEXT,
                section_category TEXT,
                primary_metric TEXT,
                sub_criterion TEXT,
                page_start INTEGER,
                page_end INTEGER,
                micro_header TEXT,
                raw_body TEXT,
                is_superseded INTEGER DEFAULT 0,
                prev_chunk_id TEXT,
                next_chunk_id TEXT,
                conclusion_chunk_id TEXT,
                supersedes_chunk_id TEXT
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                chunk_id UNINDEXED,
                micro_header,
                raw_body
            );
            """
        )
        dst_conn.commit()
    finally:
        src_conn.close()
        dst_conn.close()


def _stage_cleanroom_indices_db(src_idx_db: Path, dst_idx_db: Path, iso2_codes: tuple[str, ...]) -> None:
    """Copy ONLY `WB-WGI` (`CC BY 4.0`) observations for the showcase jurisdictions."""
    with IndicesVaultStore(dst_idx_db, read_only=False):
        pass
    src_uri = f"file:{src_idx_db.resolve().as_posix()}?mode=ro"
    src_conn = sqlite3.connect(src_uri, uri=True)
    dst_conn = sqlite3.connect(str(dst_idx_db))
    try:
        idx_ph = ",".join("?" for _ in CLEANROOM_INDEX_IDS)
        jur_ph = ",".join("?" for _ in iso2_codes)
        params = (*sorted(CLEANROOM_INDEX_IDS), *iso2_codes)
        rows = src_conn.execute(
            f"SELECT * FROM index_observations WHERE index_id IN ({idx_ph}) AND jurisdiction_iso2 IN ({jur_ph})",  # nosec B608
            params,
        ).fetchall()
        if rows:
            col_ph = ",".join("?" for _ in rows[0])
            dst_conn.executemany(
                f"INSERT OR REPLACE INTO index_observations VALUES ({col_ph})",  # nosec B608
                rows,
            )
        dst_conn.commit()
    finally:
        src_conn.close()
        dst_conn.close()


def _stage_cleanroom_live_db(src_live_db: Path | None, dst_live_db: Path) -> None:
    """Copy ONLY Apache-2.0-compatible `CLEANROOM_LIVE_SOURCE_IDS` snapshots and slices."""
    with LiveEvidenceStore(dst_live_db):
        pass
    if src_live_db is None or not src_live_db.is_file():
        return

    src_uri = f"file:{src_live_db.resolve().as_posix()}?mode=ro"
    src_conn = sqlite3.connect(src_uri, uri=True)
    dst_conn = sqlite3.connect(str(dst_live_db))
    try:
        src_ph = ",".join("?" for _ in CLEANROOM_LIVE_SOURCE_IDS)
        allowed_srcs = tuple(sorted(CLEANROOM_LIVE_SOURCE_IDS))
        snaps = src_conn.execute(
            f"SELECT * FROM web_snapshots WHERE source_id IN ({src_ph})",  # nosec B608
            allowed_srcs,
        ).fetchall()
        if snaps:
            s_ph = ",".join("?" for _ in snaps[0])
            dst_conn.executemany(
                f"INSERT OR REPLACE INTO web_snapshots VALUES ({s_ph})",  # nosec B608
                snaps,
            )
        slices = src_conn.execute(
            f"SELECT * FROM live_slices WHERE source_id IN ({src_ph})",  # nosec B608
            allowed_srcs,
        ).fetchall()
        if slices:
            sl_ph = ",".join("?" for _ in slices[0])
            dst_conn.executemany(
                f"INSERT OR REPLACE INTO live_slices VALUES ({sl_ph})",  # nosec B608
                slices,
            )
            slice_ids = [row[0] for row in slices]
            # Copy live_slice_jurisdictions in batches of 400
            for offset in range(0, len(slice_ids), 400):
                batch = slice_ids[offset : offset + 400]
                b_ph = ",".join("?" for _ in batch)
                j_rows = src_conn.execute(
                    f"SELECT * FROM live_slice_jurisdictions WHERE slice_id IN ({b_ph})",  # nosec B608
                    batch,
                ).fetchall()
                if j_rows:
                    j_ph = ",".join("?" for _ in j_rows[0])
                    dst_conn.executemany(
                        f"INSERT OR REPLACE INTO live_slice_jurisdictions VALUES ({j_ph})",  # nosec B608
                        j_rows,
                    )
        dst_conn.execute("INSERT INTO live_slices_fts(live_slices_fts) VALUES('rebuild');")
        dst_conn.commit()
    finally:
        src_conn.close()
        dst_conn.close()


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(
        description="Generate clean-room reference Country Risk Dossiers, Deltas & Portfolio Benchmarks under examples/"
    )
    parser.add_argument(
        "--out-dir",
        default=str(REPO_ROOT / "examples"),
        help="Target examples directory (default: <repo>/examples)",
    )
    parser.add_argument(
        "--fatf-db",
        default=str(settings.fatf_rag_db_path) if settings.fatf_rag_db_path else "",
        help="Optional source fatf_rag.db (stages factual ratings_truth only, zero prose chunks)",
    )
    parser.add_argument(
        "--indices-db",
        default=(
            str(settings.indices_vault_db_path)
            if settings.indices_vault_db_path.is_file()
            else ""
        ),
        help="Optional source indices_vault.db (stages WB-WGI CC BY 4.0 only)",
    )
    parser.add_argument(
        "--live-db",
        default=(
            str(settings.live_evidence_db_path)
            if settings.live_evidence_db_path.is_file()
            else ""
        ),
        help="Optional source live_evidence.db (stages Public Domain / CC0 / CC BY 4.0 / OGL-UK-3.0 sources only)",
    )
    args = parser.parse_args()

    out_root = Path(args.out_dir)
    dossiers_dir = out_root / "dossiers"
    deltas_dir = out_root / "deltas"
    benchmarks_dir = out_root / "benchmarks"
    for d in (dossiers_dir, deltas_dir, benchmarks_dir):
        d.mkdir(parents=True, exist_ok=True)

    iso2s = tuple(x[0] for x in SHOWCASE_BASKET)
    iso3s = tuple(x[1] for x in SHOWCASE_BASKET)
    specs = load_taxonomy_specs(
        REPO_ROOT / "config" / "specs",
        include_baselines=True,
        include_fincen_priorities=True,
    )
    seed_dir = REPO_ROOT / "data" / "seeders"

    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        staged_fatf = tmp_p / "clean_fatf_truth.db"
        staged_idx = tmp_p / "clean_indices.db"
        staged_live = tmp_p / "clean_live.db"
        staged_audit = tmp_p / "clean_audit_spine.db"

        has_fatf = bool(args.fatf_db and Path(args.fatf_db).is_file())
        if has_fatf:
            _stage_cleanroom_fatf_truth_db(Path(args.fatf_db), staged_fatf, iso3s)

        has_idx = bool(args.indices_db and Path(args.indices_db).is_file())
        if has_idx:
            _stage_cleanroom_indices_db(Path(args.indices_db), staged_idx, iso2s)

        _stage_cleanroom_live_db(Path(args.live_db) if args.live_db else None, staged_live)

        with AuthorityLedgerStore(":memory:") as ledger:
            seed_v03_ledger(ledger)
            oci_data = json.loads((seed_dir / "ocindex_countries.json").read_text(encoding="utf-8"))
            register_ocindex_inventory_in_store(ledger, oci_data["countries"])
            seed_egmont_fiu_snapshot(ledger, seed_dir / "egmont_fiu_roster.json")
            seed_bis_central_bank_snapshot(ledger, seed_dir / "bis_central_banks.json")
            seed_iosco_securities_snapshot(ledger, seed_dir / "iosco_securities_regulators.json")

            fatf_vault = FatfVaultClient(staged_fatf, read_only=True) if has_fatf else None
            idx_vault = IndicesVaultStore(staged_idx, read_only=True) if has_idx else None
            live_store = LiveEvidenceStore(staged_live)
            audit_store = AuditSpineStore(staged_audit)

            try:
                seed_oecd_wgb_snapshot(ledger, seed_dir / "oecd_wgb_evaluations.json")
                seed_imf_snapshot(ledger, seed_dir / "imf_country_reports.json")
                if not live_store.query_slices(source_ids=("OECD-WGB",), limit=1):
                    ingest_oecd_wgb_catalog_snapshots(
                        live_store,
                        load_oecd_wgb_snapshot_json(seed_dir / "oecd_wgb_evaluations.json"),
                    )
                if not live_store.query_slices(source_ids=("IMF-A4",), limit=1):
                    ingest_imf_catalog_snapshots(
                        live_store,
                        load_imf_snapshot_json(seed_dir / "imf_country_reports.json"),
                    )
                if not live_store.query_slices(slot_hint="fatf_monitoring_status", limit=1):
                    ingest_fatf_monitoring_snapshots(
                        live_store,
                        load_fatf_monitoring_snapshot_json(seed_dir / "fatf_monitoring_status.json"),
                    )

                resolver = PreflightTruthResolver(
                    ledger_store=ledger,
                    fatf_vault=fatf_vault,
                    indices_vault=idx_vault,
                )
                extractor, validator = build_llm_components(
                    mode=LlmExecutionMode.OFFLINE,
                    ledger_store=ledger,
                    base_url=settings.local_llm_base_url,
                    model=settings.local_llm_model,
                )
                orchestrator = SectionResearchOrchestrator(
                    preflight_resolver=resolver,
                    validator=validator,
                    extractor=extractor,
                    live_store=live_store,
                )

                bundles_2023: dict[str, AuditBundleSnapshot] = {}
                for iso2, _, slug in SHOWCASE_BASKET:
                    delivs = orchestrator.run_sections(
                        iso2,
                        specs=specs,
                        min_pub_date="2023-01-01",
                    )
                    dossier = compile_country_dossier(delivs, min_pub_date="2023-01-01")
                    md_text = dossier.to_markdown()
                    run_rec = audit_store.record_dossier_run(
                        dossier,
                        llm_mode=LlmExecutionMode.OFFLINE,
                        markdown_override=md_text,
                    )
                    bundle = build_audit_bundle_from_dossier(
                        dossier,
                        run_record=run_rec,
                        llm_mode=LlmExecutionMode.OFFLINE,
                        markdown_override=md_text,
                    )
                    bundles_2023[iso2] = bundle

                    (dossiers_dir / f"{slug}_dossier.md").write_text(md_text, encoding="utf-8")
                    export_audit_bundle_json(bundle, dossiers_dir / f"{slug}_bundle.json")

                # Generate Panama Run-to-Run Delta Report (2023-01-01 cutoff vs. 2025-01-01 cutoff)
                pa_2025_delivs = orchestrator.run_sections(
                    "PA",
                    specs=specs,
                    min_pub_date="2025-01-01",
                )
                pa_2025_dossier = compile_country_dossier(pa_2025_delivs, min_pub_date="2025-01-01")
                pa_2025_md = pa_2025_dossier.to_markdown()
                pa_2025_rec = audit_store.record_dossier_run(
                    pa_2025_dossier,
                    llm_mode=LlmExecutionMode.OFFLINE,
                    markdown_override=pa_2025_md,
                )
                pa_2025_bundle = build_audit_bundle_from_dossier(
                    pa_2025_dossier,
                    run_record=pa_2025_rec,
                    llm_mode=LlmExecutionMode.OFFLINE,
                    markdown_override=pa_2025_md,
                )
                pa_diff = diff_audit_bundles(bundles_2023["PA"], pa_2025_bundle)
                (deltas_dir / "panama_pa_cutoff_2023_vs_2025_delta.md").write_text(
                    pa_diff.to_markdown(), encoding="utf-8"
                )
                (deltas_dir / "panama_pa_cutoff_2023_vs_2025_delta.json").write_text(
                    pa_diff.to_json(indent=2), encoding="utf-8"
                )

                # Generate 4-Jurisdiction Cross-Country Portfolio Risk Benchmark
                benchmark = benchmark_audit_bundles(
                    tuple(bundles_2023[iso2] for iso2, _, _ in SHOWCASE_BASKET),
                    benchmark_title="Cross-Jurisdiction Financial Crimes Risk Benchmark (`IR`, `MX`, `PA`, `MT`)",
                )
                (benchmarks_dir / "portfolio_benchmark_ir_mx_pa_mt.md").write_text(
                    benchmark.to_markdown(), encoding="utf-8"
                )
                (benchmarks_dir / "portfolio_benchmark_ir_mx_pa_mt.json").write_text(
                    benchmark.to_json(indent=2), encoding="utf-8"
                )
                print(
                    f"Generated 4 dossiers, 1 delta report, and 1 portfolio benchmark under {out_root}"
                )
            finally:
                for st in (fatf_vault, idx_vault, live_store, audit_store):
                    if st is not None:
                        st.close()


if __name__ == "__main__":
    main()
