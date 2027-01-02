#!/usr/bin/env python3
"""
Multi-Country Portfolio Risk Benchmarking & Comparative Matrix CLI (`UD-032`, Milestone M18).

Examples:
    # 1. Compare portable JSON Audit Bundles directly:
    python3 scripts/benchmark_country_portfolio.py --bundle-jsons pa.json mt.json mx.json ir.json

    # 2. Compare latest persisted runs per country in AuditSpineStore:
    python3 scripts/benchmark_country_portfolio.py PA,MT,MX,IR --from-audit-db --audit-db audit_spine.db

    # 3. Run live multi-country 10-section research and compile comparative matrices + JSON bundle:
    python3 scripts/benchmark_country_portfolio.py PA,MT,MX,IR ALL 2023-01-01 --out benchmark.md --out-json benchmark.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.ingestion import LiveEvidenceStore
from fincrime_research.ledger import (
    AuthorityLedgerStore,
    bootstrap_authorities_from_fatf_vault,
    ingest_fatf_monitoring_snapshots,
    load_fatf_monitoring_snapshot_json,
    register_ocindex_inventory_in_store,
    seed_bis_central_bank_snapshot,
    seed_egmont_fiu_snapshot,
    seed_imf_snapshot,
    seed_investigative_feeds_snapshot,
    seed_iosco_securities_snapshot,
    seed_oecd_wgb_snapshot,
    seed_v03_ledger,
)
from fincrime_research.models import LlmExecutionMode
from fincrime_research.orchestrator import SectionResearchOrchestrator, build_llm_components
from fincrime_research.specs import (
    load_subject_map_yaml,
    load_taxonomy_specs,
    resolve_section_spec_path,
)
from fincrime_research.validation import (
    AuditBundleSnapshot,
    AuditSpineStore,
    benchmark_audit_bundles,
    benchmark_audit_spine_jurisdictions,
    build_audit_bundle_from_dossier,
    compile_country_dossier,
    load_audit_bundle_json,
)
from fincrime_research.vault import (
    FatfVaultClient,
    IncsrVintageStore,
    IndicesVaultStore,
    PreflightTruthResolver,
)


def _parse_jurisdiction_basket(raw: str) -> list[str]:
    tokens = [tok.strip() for tok in raw.split(",") if tok.strip()]
    seen: list[str] = []
    for tok in tokens:
        if tok.upper() not in {x.upper() for x in seen}:
            seen.append(tok)
    return seen


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(
        description="Compile Multi-Country Portfolio Risk Benchmark Matrices (Table Π0–ΠC) across 2+ jurisdictions"
    )
    parser.add_argument(
        "jurisdictions",
        nargs="?",
        default="",
        help="Comma-separated basket of jurisdictions (e.g. 'PA,MT,MX,IR')",
    )
    parser.add_argument(
        "report_section",
        nargs="?",
        default="ALL",
        help="Section ID, 'FINCEN_PRIORITIES', or 'ALL' for live basket execution (default: ALL)",
    )
    parser.add_argument(
        "min_pub_date",
        nargs="?",
        default="",
        help="Optional oldest acceptable publication date YYYY-MM-DD for live basket execution",
    )
    parser.add_argument(
        "--bundle-jsons",
        nargs="+",
        default=[],
        help="Two or more portable JSON Audit Bundle paths to benchmark directly without re-running research",
    )
    parser.add_argument(
        "--from-audit-db",
        action="store_true",
        help="Load the newest persisted run per jurisdiction from --audit-db rather than executing live research",
    )
    parser.add_argument(
        "--audit-db",
        default=(
            str(settings.audit_spine_db_path)
            if settings.audit_spine_db_path.is_file()
            else ""
        ),
        help="Optional SQLite AuditSpineStore path (persists live runs or reads runs with --from-audit-db)",
    )
    parser.add_argument(
        "--ledger-db",
        default=(
            str(settings.authority_ledger_db_path)
            if settings.authority_ledger_db_path.is_file()
            else ":memory:"
        ),
        help="Path to authority_ledger.db (default: AUTHORITY_LEDGER_DB_PATH or :memory:)",
    )
    parser.add_argument(
        "--fatf-db",
        default=str(settings.fatf_rag_db_path) if settings.fatf_rag_db_path else "",
        help="Read-only path to fatf_rag.db",
    )
    parser.add_argument(
        "--indices-db",
        default=(
            str(settings.indices_vault_db_path)
            if settings.indices_vault_db_path.is_file()
            else ""
        ),
        help="Optional path to indices_vault.db",
    )
    parser.add_argument(
        "--live-db",
        default=(
            str(settings.live_evidence_db_path)
            if settings.live_evidence_db_path.is_file()
            else ""
        ),
        help="Optional path to live_evidence.db",
    )
    parser.add_argument(
        "--incsr-db",
        default=(
            str(settings.incsr_vault_db_path)
            if settings.incsr_vault_db_path.is_file()
            else ""
        ),
        help="Optional path to incsr_vault.db",
    )
    parser.add_argument(
        "--llm-mode",
        choices=[m.value for m in LlmExecutionMode],
        default=LlmExecutionMode.OFFLINE.value,
        help="Local small-LLM execution mode (default: offline)",
    )
    parser.add_argument("--llm-base-url", default=settings.local_llm_base_url)
    parser.add_argument("--llm-model", default=settings.local_llm_model)
    parser.add_argument("--title", default="", help="Optional custom benchmark report title")
    parser.add_argument("--out", default="", help="Optional output Markdown file path")
    parser.add_argument(
        "--out-json",
        default="",
        help="Optional output path for SHA-256-attested fincrime_portfolio_benchmark.v1 JSON",
    )
    args = parser.parse_args()

    specs_dir = REPO_ROOT / "config" / "specs"
    specs_by_id = {sp.section_id: sp for sp in load_taxonomy_specs(specs_dir)}

    if args.bundle_jsons:
        if len(args.bundle_jsons) < 2:
            parser.error("--bundle-jsons requires at least 2 JSON Audit Bundle paths.")
        bundles = [load_audit_bundle_json(p, verify_digest=True) for p in args.bundle_jsons]
        benchmark = benchmark_audit_bundles(bundles, benchmark_title=args.title or None)
    elif args.from_audit_db:
        basket = _parse_jurisdiction_basket(args.jurisdictions)
        if len(basket) < 2:
            parser.error("Provide at least 2 comma-separated jurisdictions (e.g. 'PA,MT,MX,IR').")
        if not args.audit_db:
            parser.error("--audit-db is required when --from-audit-db is specified.")
        with AuditSpineStore(args.audit_db) as store:
            benchmark = benchmark_audit_spine_jurisdictions(
                store,
                basket,
                specs_by_id=specs_by_id,
                benchmark_title=args.title or None,
            )
    else:
        basket = _parse_jurisdiction_basket(args.jurisdictions)
        if len(basket) < 2:
            parser.error(
                "Provide at least 2 comma-separated jurisdictions (e.g. 'PA,MT,MX,IR') or pass --bundle-jsons."
            )
        sec_token = args.report_section.strip().upper()
        if sec_token in ("ALL", "FULL_REPORT"):
            specs = load_taxonomy_specs(
                specs_dir, include_baselines=True, include_fincen_priorities=True
            )
        elif sec_token in ("FINCEN_PRIORITIES", "FINCEN"):
            specs = load_taxonomy_specs(
                specs_dir, include_baselines=False, include_fincen_priorities=True
            )
        else:
            specs = (load_subject_map_yaml(resolve_section_spec_path(args.report_section, specs_dir)),)

        seed_dir = REPO_ROOT / "data" / "seeders"
        fatf_mon_json = seed_dir / "fatf_monitoring_status.json"
        live_db_target = args.live_db or (":memory:" if fatf_mon_json.is_file() else "")

        with AuthorityLedgerStore(args.ledger_db) as ledger:
            seed_v03_ledger(ledger)
            oci_data = json.loads((seed_dir / "ocindex_countries.json").read_text(encoding="utf-8"))
            register_ocindex_inventory_in_store(ledger, oci_data["countries"])
            seed_egmont_fiu_snapshot(ledger, seed_dir / "egmont_fiu_roster.json")
            seed_bis_central_bank_snapshot(ledger, seed_dir / "bis_central_banks.json")
            for fname, fn in (
                ("iosco_securities_regulators.json", seed_iosco_securities_snapshot),
                ("oecd_wgb_evaluations.json", seed_oecd_wgb_snapshot),
                ("imf_country_reports.json", seed_imf_snapshot),
                ("investigative_feeds_catalog.json", seed_investigative_feeds_snapshot),
            ):
                p = seed_dir / fname
                if p.is_file():
                    fn(ledger, p)

            fatf_vault = FatfVaultClient(args.fatf_db, read_only=True) if args.fatf_db else None
            idx_vault = IndicesVaultStore(args.indices_db, read_only=True) if args.indices_db else None
            live_store = LiveEvidenceStore(live_db_target) if live_db_target else None
            incsr_store = IncsrVintageStore(args.incsr_db, read_only=True) if args.incsr_db else None
            audit_store = AuditSpineStore(args.audit_db) if args.audit_db else None

            try:
                if fatf_vault is not None:
                    bootstrap_authorities_from_fatf_vault(ledger, fatf_vault)
                if (
                    live_store is not None
                    and fatf_mon_json.is_file()
                    and not live_store.query_slices(slot_hint="fatf_monitoring_status", limit=1)
                ):
                    ingest_fatf_monitoring_snapshots(
                        live_store, load_fatf_monitoring_snapshot_json(fatf_mon_json)
                    )

                resolver = PreflightTruthResolver(
                    ledger_store=ledger,
                    fatf_vault=fatf_vault,
                    indices_vault=idx_vault,
                )
                extractor, validator = build_llm_components(
                    mode=args.llm_mode,
                    ledger_store=ledger,
                    base_url=args.llm_base_url,
                    model=args.llm_model,
                )
                orchestrator = SectionResearchOrchestrator(
                    preflight_resolver=resolver,
                    validator=validator,
                    extractor=extractor,
                    live_store=live_store,
                    incsr_store=incsr_store,
                )

                bundles: list[AuditBundleSnapshot] = []
                for jur in basket:
                    delivs = orchestrator.run_sections(
                        jur,
                        specs=specs,
                        min_pub_date=args.min_pub_date or None,
                    )
                    dossier = compile_country_dossier(
                        delivs,
                        min_pub_date=args.min_pub_date or None,
                    )
                    run_rec = (
                        audit_store.record_dossier_run(dossier, llm_mode=args.llm_mode)
                        if audit_store is not None
                        else None
                    )
                    bundles.append(
                        build_audit_bundle_from_dossier(
                            dossier,
                            run_record=run_rec,
                            llm_mode=args.llm_mode,
                        )
                    )
                benchmark = benchmark_audit_bundles(bundles, benchmark_title=args.title or None)
            finally:
                for st in (fatf_vault, idx_vault, live_store, incsr_store, audit_store):
                    if st is not None:
                        st.close()

    md = benchmark.to_markdown()
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(md, encoding="utf-8")
    if args.out_json:
        out_jp = Path(args.out_json)
        out_jp.parent.mkdir(parents=True, exist_ok=True)
        out_jp.write_text(benchmark.to_json(indent=2), encoding="utf-8")
    print(md, end="")


if __name__ == "__main__":
    main()
