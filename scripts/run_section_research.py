#!/usr/bin/env python3
"""
End-to-End Section Research Runner CLI (`UD-001`..`UD-006`, `UD-013`, `UD-014`, Milestone M5).

Usage:
    python3 scripts/run_section_research.py <country_iso> <report_section> <oldest_acceptable_pub_date>

Example:
    python3 scripts/run_section_research.py PA beneficial_ownership_and_transparency 2023-01-01
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.ingestion import LiveEvidenceStore, OnDemandLeadFetcher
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
    AuditSpineStore,
    build_audit_bundle_from_dossier,
    build_audit_bundle_from_section,
    compile_country_dossier,
    export_audit_bundle_json,
)
from fincrime_research.vault import (
    FatfVaultClient,
    IncsrVintageStore,
    IndicesVaultStore,
    PreflightTruthResolver,
)


def _resolve_spec_path(section_arg: str) -> Path:
    direct = Path(section_arg)
    if direct.is_file():
        return direct
    candidate = REPO_ROOT / "config" / "specs" / f"{section_arg}.yaml"
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(
        f"Section spec '{section_arg}' not found directly or under config/specs/*.yaml"
    )


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(
        description="Run validation-first FinCrime section research (<country_iso> <section|FINCEN_PRIORITIES|ALL> <min_pub_date>)"
    )
    parser.add_argument(
        "--list-sections",
        action="store_true",
        help="List all 10 registered sections (2 Control Baselines + 8 FinCEN National Priorities) and exit",
    )
    parser.add_argument(
        "jurisdiction",
        nargs="?",
        default="",
        help="ISO-2 ('PA'), ISO-3 ('PAN'), subdivision ('AE-DU'), or country name",
    )
    parser.add_argument(
        "report_section",
        nargs="?",
        default="ALL",
        help="Section ID (e.g., 'fincen_corruption'), 'FINCEN_PRIORITIES' (all 8 priorities), 'ALL' (all 10 sections), or YAML path",
    )
    parser.add_argument(
        "min_pub_date",
        nargs="?",
        default="",
        help="Oldest acceptable publication date YYYY-MM-DD (optional)",
    )
    parser.add_argument(
        "--ledger-db",
        default=(
            str(settings.authority_ledger_db_path)
            if settings.authority_ledger_db_path.is_file()
            else ":memory:"
        ),
        help="Path to persistent authority_ledger.db containing harvested sitemaps (default: AUTHORITY_LEDGER_DB_PATH or :memory:)",
    )
    parser.add_argument(
        "--fatf-db",
        default=str(settings.fatf_rag_db_path) if settings.fatf_rag_db_path else "",
        help="Read-only path to fatf_rag.db (default: FATF_RAG_DB_PATH)",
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
        "--fetch-live-leads",
        action="store_true",
        help="Enable bounded on-demand Crawlberg/Kreuzberg fetching of uncached country leads from authority_ledger.db into live_evidence.db",
    )
    parser.add_argument(
        "--max-fetches-per-slot",
        type=int,
        default=2,
        help="Maximum live HTTP fetches per unresolved slot when --fetch-live-leads is active (default: 2)",
    )
    parser.add_argument(
        "--max-fetches-per-run",
        type=int,
        default=12,
        help="Maximum total live HTTP fetches per CLI run when --fetch-live-leads is active (default: 12)",
    )
    parser.add_argument(
        "--llm-mode",
        choices=[m.value for m in LlmExecutionMode],
        default=LlmExecutionMode.OFFLINE.value,
        help="Local 14B-32B small-LLM execution mode: offline (default), judge-only, or extract-and-judge",
    )
    parser.add_argument(
        "--llm-base-url",
        default=settings.local_llm_base_url,
        help=f"OpenAI-compatible local LLM endpoint (default: {settings.local_llm_base_url})",
    )
    parser.add_argument(
        "--llm-model",
        default=settings.local_llm_model,
        help=f"Local 14B-32B model identifier (default: {settings.local_llm_model})",
    )
    parser.add_argument(
        "--max-corroborating-sources",
        type=int,
        default=2,
        help="Maximum independent authorities evaluated per slot to surface supports/CONTESTED edges (default: 2)",
    )
    parser.add_argument(
        "--no-rollup",
        action="store_true",
        help="Disable unified Country Risk Dossier rollup + Master Evidence deduplication on multi-section runs",
    )
    parser.add_argument(
        "--audit-db",
        default=(
            str(settings.audit_spine_db_path)
            if settings.audit_spine_db_path.is_file()
            else ""
        ),
        help="Optional SQLite Audit Spine path to persist immutable run, claim, rejection & provenance records",
    )
    parser.add_argument("--out", default="", help="Optional output Markdown file path")
    parser.add_argument(
        "--out-json",
        default="",
        help="Optional output path for portable SHA-256-attested JSON Audit Bundle",
    )
    args = parser.parse_args()
    specs_dir = REPO_ROOT / "config" / "specs"

    if args.list_sections:
        for sp in load_taxonomy_specs(specs_dir):
            badge = (
                f"FinCEN Priority ({sp.fincen_priority_name})"
                if sp.fincen_priority_name
                else "Control Baseline"
            )
            print(f"{sp.section_id:<44} | {badge:<52} | {len(sp.slots)} slots")
        return

    if not args.jurisdiction:
        parser.error("jurisdiction is required unless --list-sections is specified.")

    sec_token = args.report_section.strip().upper()
    if sec_token in ("ALL", "FULL_REPORT"):
        specs = load_taxonomy_specs(specs_dir, include_baselines=True, include_fincen_priorities=True)
    elif sec_token in ("FINCEN_PRIORITIES", "FINCEN"):
        specs = load_taxonomy_specs(specs_dir, include_baselines=False, include_fincen_priorities=True)
    else:
        specs = (load_subject_map_yaml(resolve_section_spec_path(args.report_section, specs_dir)),)

    seed_dir = REPO_ROOT / "data" / "seeders"
    fatf_mon_json = seed_dir / "fatf_monitoring_status.json"

    live_db_target = args.live_db or (
        ":memory:" if (args.fetch_live_leads or fatf_mon_json.is_file()) else ""
    )

    with AuthorityLedgerStore(args.ledger_db) as ledger:
        seed_v03_ledger(ledger)
        oci_data = json.loads((seed_dir / "ocindex_countries.json").read_text(encoding="utf-8"))
        register_ocindex_inventory_in_store(ledger, oci_data["countries"])
        seed_egmont_fiu_snapshot(ledger, seed_dir / "egmont_fiu_roster.json")
        seed_bis_central_bank_snapshot(ledger, seed_dir / "bis_central_banks.json")
        iosco_json = seed_dir / "iosco_securities_regulators.json"
        if iosco_json.is_file():
            seed_iosco_securities_snapshot(ledger, iosco_json)
        oecd_json = seed_dir / "oecd_wgb_evaluations.json"
        if oecd_json.is_file():
            seed_oecd_wgb_snapshot(ledger, oecd_json)
        imf_json = seed_dir / "imf_country_reports.json"
        if imf_json.is_file():
            seed_imf_snapshot(ledger, imf_json)
        inv_json = seed_dir / "investigative_feeds_catalog.json"
        if inv_json.is_file():
            seed_investigative_feeds_snapshot(ledger, inv_json)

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

            lead_fetcher = (
                OnDemandLeadFetcher(
                    ledger_store=ledger,
                    live_store=live_store,
                    max_fetches_per_slot=args.max_fetches_per_slot,
                    max_fetches_per_run=args.max_fetches_per_run,
                )
                if (args.fetch_live_leads and live_store is not None)
                else None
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
                lead_fetcher=lead_fetcher,
                max_corroborating_sources=args.max_corroborating_sources,
            )
            deliverables = orchestrator.run_sections(
                args.jurisdiction,
                specs=specs,
                min_pub_date=args.min_pub_date or None,
            )
            run_rec = None
            if len(deliverables) > 1 and not args.no_rollup:
                dossier_deliv = compile_country_dossier(
                    deliverables,
                    min_pub_date=args.min_pub_date or None,
                )
                md = dossier_deliv.to_markdown()
                if audit_store is not None:
                    run_rec = audit_store.record_dossier_run(
                        dossier_deliv,
                        llm_mode=args.llm_mode,
                        markdown_override=md,
                    )
                if args.out_json:
                    bundle = build_audit_bundle_from_dossier(
                        dossier_deliv,
                        run_record=run_rec,
                        llm_mode=args.llm_mode,
                        markdown_override=md,
                    )
                    export_audit_bundle_json(bundle, args.out_json)
            else:
                md = "\n\n---\n\n".join(d.to_markdown() for d in deliverables)
                if len(deliverables) == 1:
                    if audit_store is not None:
                        run_rec = audit_store.record_section_run(
                            deliverables[0],
                            min_pub_date=args.min_pub_date or None,
                            llm_mode=args.llm_mode,
                        )
                    if args.out_json:
                        bundle = build_audit_bundle_from_section(
                            deliverables[0],
                            min_pub_date=args.min_pub_date or None,
                            run_record=run_rec,
                            llm_mode=args.llm_mode,
                        )
                        export_audit_bundle_json(bundle, args.out_json)
                else:
                    unrolled_dossier = compile_country_dossier(
                        deliverables,
                        min_pub_date=args.min_pub_date or None,
                    )
                    if audit_store is not None:
                        run_rec = audit_store.record_dossier_run(
                            unrolled_dossier,
                            llm_mode=args.llm_mode,
                            markdown_override=md,
                        )
                    if args.out_json:
                        bundle = build_audit_bundle_from_dossier(
                            unrolled_dossier,
                            run_record=run_rec,
                            llm_mode=args.llm_mode,
                            markdown_override=md,
                        )
                        export_audit_bundle_json(bundle, args.out_json)
            if args.out:
                out_p = Path(args.out)
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(md, encoding="utf-8")
            print(md)
        finally:
            if fatf_vault is not None:
                fatf_vault.close()
            if idx_vault is not None:
                idx_vault.close()
            if live_store is not None:
                live_store.close()
            if incsr_store is not None:
                incsr_store.close()
            if audit_store is not None:
                audit_store.close()


if __name__ == "__main__":
    main()
