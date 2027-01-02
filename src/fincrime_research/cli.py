"""
Installable Console Entrypoints (`pyproject.toml` `[project.scripts]`, `UD-034`, Milestone M20).

Provides the canonical CLI implementations for:
  - `fincrime-research` (`run_research_main`)
  - `fincrime-diff` (`diff_dossiers_main`)
  - `fincrime-benchmark` (`benchmark_portfolio_main`)
  - `fincrime-verify` (`verify_bundle_main`)
  - `fincrime-preflight` (`inspect_preflight_main`)
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Sequence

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
    VERIFICATION_REPORT_SCHEMA_VERSION,
    AuditBundleSnapshot,
    AuditSpineStore,
    benchmark_audit_bundles,
    benchmark_audit_spine_jurisdictions,
    build_audit_bundle_from_dossier,
    build_audit_bundle_from_section,
    compile_country_dossier,
    diff_audit_bundles,
    diff_audit_spine_runs,
    diff_latest_jurisdiction_runs,
    export_audit_bundle_json,
    load_audit_bundle_json,
    verify_artifact_batch,
    verify_json_artifact_file,
)
from fincrime_research.vault import (
    FatfVaultClient,
    IncsrVintageStore,
    IndicesVaultStore,
    PreflightTruthResolver,
)


def _resolve_workspace_root() -> Path:
    """Resolve repository/workspace root containing `config/specs` and `data/seeders`."""
    env_root = os.environ.get("FINCRIME_REPO_ROOT", "").strip()
    if env_root and Path(env_root).is_dir():
        return Path(env_root).resolve()
    pkg_checkout_root = Path(__file__).resolve().parents[2]
    if (pkg_checkout_root / "config" / "specs").is_dir():
        return pkg_checkout_root
    return Path.cwd()


def _seed_standard_ledger(ledger: AuthorityLedgerStore, seed_dir: Path) -> None:
    seed_v03_ledger(ledger)
    oci_file = seed_dir / "ocindex_countries.json"
    if oci_file.is_file():
        oci_data = json.loads(oci_file.read_text(encoding="utf-8"))
        register_ocindex_inventory_in_store(ledger, oci_data["countries"])
    for fname, fn in (
        ("egmont_fiu_roster.json", seed_egmont_fiu_snapshot),
        ("bis_central_banks.json", seed_bis_central_bank_snapshot),
        ("iosco_securities_regulators.json", seed_iosco_securities_snapshot),
        ("oecd_wgb_evaluations.json", seed_oecd_wgb_snapshot),
        ("imf_country_reports.json", seed_imf_snapshot),
        ("investigative_feeds_catalog.json", seed_investigative_feeds_snapshot),
    ):
        fpath = seed_dir / fname
        if fpath.is_file():
            fn(ledger, fpath)


def run_research_main(argv: Sequence[str] | None = None) -> None:
    """Entrypoint for `fincrime-research` / `scripts/run_section_research.py`."""
    repo_root = _resolve_workspace_root()
    settings = Settings.from_env(dotenv_path=repo_root / ".env")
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
        help="Path to persistent authority_ledger.db (default: AUTHORITY_LEDGER_DB_PATH or :memory:)",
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
        help="Enable bounded on-demand Crawlberg/Kreuzberg fetching of uncached country leads",
    )
    parser.add_argument("--max-fetches-per-slot", type=int, default=2)
    parser.add_argument("--max-fetches-per-run", type=int, default=12)
    parser.add_argument(
        "--llm-mode",
        choices=[m.value for m in LlmExecutionMode],
        default=LlmExecutionMode.OFFLINE.value,
        help="Local 14B-32B small-LLM execution mode: offline (default), judge-only, or extract-and-judge",
    )
    parser.add_argument("--llm-base-url", default=settings.local_llm_base_url)
    parser.add_argument("--llm-model", default=settings.local_llm_model)
    parser.add_argument("--max-corroborating-sources", type=int, default=2)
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
    args = parser.parse_args(argv)
    specs_dir = repo_root / "config" / "specs"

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

    seed_dir = repo_root / "data" / "seeders"
    fatf_mon_json = seed_dir / "fatf_monitoring_status.json"
    live_db_target = args.live_db or (
        ":memory:" if (args.fetch_live_leads or fatf_mon_json.is_file()) else ""
    )

    with AuthorityLedgerStore(args.ledger_db) as ledger:
        _seed_standard_ledger(ledger, seed_dir)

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
            for st in (fatf_vault, idx_vault, live_store, incsr_store, audit_store):
                if st is not None:
                    st.close()


def diff_dossiers_main(argv: Sequence[str] | None = None) -> None:
    """Entrypoint for `fincrime-diff` / `scripts/diff_country_dossiers.py`."""
    repo_root = _resolve_workspace_root()
    settings = Settings.from_env(dotenv_path=repo_root / ".env")
    parser = argparse.ArgumentParser(
        description="Compare two Country Risk Dossier runs or export SHA-256-attested JSON Audit Bundles"
    )
    parser.add_argument(
        "--audit-db",
        default=(
            str(settings.audit_spine_db_path)
            if settings.audit_spine_db_path.is_file()
            else ""
        ),
        help="Path to SQLite AuditSpineStore database (default: AUDIT_SPINE_DB_PATH)",
    )
    parser.add_argument("--list-runs", action="store_true")
    parser.add_argument("--export-run", default="")
    parser.add_argument("--jurisdiction", default="")
    parser.add_argument("--base-run", default="")
    parser.add_argument("--target-run", default="")
    parser.add_argument("--base-json", default="")
    parser.add_argument("--target-json", default="")
    parser.add_argument("--limit", type=int, default=25)
    parser.add_argument("--out", default="")
    parser.add_argument("--out-json", default="")
    args = parser.parse_args(argv)

    specs_dir = repo_root / "config" / "specs"
    specs_by_id = (
        {sp.section_id: sp for sp in load_taxonomy_specs(specs_dir)}
        if specs_dir.is_dir()
        else None
    )

    if args.list_runs:
        if not args.audit_db:
            parser.error("--audit-db is required with --list-runs.")
        with AuditSpineStore(args.audit_db) as store:
            runs = (
                store.list_runs_for_jurisdiction(args.jurisdiction, limit=args.limit)
                if args.jurisdiction
                else store.list_runs(limit=args.limit)
            )
            for rec in runs:
                print(
                    f"{rec.run_id} | {rec.created_at} | {rec.jurisdiction_label:<24} | "
                    f"sections={rec.section_count:<2} | slots={rec.active_slot_count:<3} | "
                    f"evs={rec.unique_evidence_count:<3} | sha256={rec.deliverable_sha256[:12]}"
                )
        return

    if args.export_run:
        if not args.audit_db:
            parser.error("--audit-db is required with --export-run.")
        with AuditSpineStore(args.audit_db) as store:
            bundle = store.export_run_bundle(
                args.export_run,
                output_path=args.out_json or None,
                specs_by_id=specs_by_id,
            )
            if not args.out_json:
                print(bundle.to_json(indent=2), end="")
        return

    if args.base_json or args.target_json:
        if not (args.base_json and args.target_json):
            parser.error("Both --base-json and --target-json must be specified together.")
        base_bundle = load_audit_bundle_json(args.base_json, verify_digest=True)
        target_bundle = load_audit_bundle_json(args.target_json, verify_digest=True)
        diff_deliv = diff_audit_bundles(base_bundle, target_bundle)
    else:
        if not args.audit_db:
            parser.error(
                "Specify either (--base-json & --target-json) or --audit-db with (--base-run & --target-run | --jurisdiction)."
            )
        with AuditSpineStore(args.audit_db) as store:
            if args.base_run or args.target_run:
                if not (args.base_run and args.target_run):
                    parser.error("Both --base-run and --target-run must be specified together.")
                diff_deliv = diff_audit_spine_runs(
                    store,
                    args.base_run,
                    args.target_run,
                    specs_by_id=specs_by_id,
                )
            elif args.jurisdiction:
                diff_deliv = diff_latest_jurisdiction_runs(
                    store,
                    args.jurisdiction,
                    specs_by_id=specs_by_id,
                )
            else:
                parser.error(
                    "Provide either (--base-run & --target-run) or --jurisdiction to compare runs in --audit-db."
                )

    md = diff_deliv.to_markdown()
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(md, encoding="utf-8")
    if args.out_json:
        out_jp = Path(args.out_json)
        out_jp.parent.mkdir(parents=True, exist_ok=True)
        out_jp.write_text(diff_deliv.to_json(indent=2), encoding="utf-8")
    print(md, end="")


def _parse_jurisdiction_basket(raw: str) -> list[str]:
    tokens = [tok.strip() for tok in raw.split(",") if tok.strip()]
    seen: list[str] = []
    for tok in tokens:
        if tok.upper() not in {x.upper() for x in seen}:
            seen.append(tok)
    return seen


def benchmark_portfolio_main(argv: Sequence[str] | None = None) -> None:
    """Entrypoint for `fincrime-benchmark` / `scripts/benchmark_country_portfolio.py`."""
    repo_root = _resolve_workspace_root()
    settings = Settings.from_env(dotenv_path=repo_root / ".env")
    parser = argparse.ArgumentParser(
        description="Compile Multi-Country Portfolio Risk Benchmark Matrices (Table Π0–ΠC) across 2+ jurisdictions"
    )
    parser.add_argument("jurisdictions", nargs="?", default="")
    parser.add_argument("report_section", nargs="?", default="ALL")
    parser.add_argument("min_pub_date", nargs="?", default="")
    parser.add_argument("--bundle-jsons", nargs="+", default=[])
    parser.add_argument("--from-audit-db", action="store_true")
    parser.add_argument(
        "--audit-db",
        default=(
            str(settings.audit_spine_db_path)
            if settings.audit_spine_db_path.is_file()
            else ""
        ),
    )
    parser.add_argument(
        "--ledger-db",
        default=(
            str(settings.authority_ledger_db_path)
            if settings.authority_ledger_db_path.is_file()
            else ":memory:"
        ),
    )
    parser.add_argument(
        "--fatf-db",
        default=str(settings.fatf_rag_db_path) if settings.fatf_rag_db_path else "",
    )
    parser.add_argument(
        "--indices-db",
        default=(
            str(settings.indices_vault_db_path)
            if settings.indices_vault_db_path.is_file()
            else ""
        ),
    )
    parser.add_argument(
        "--live-db",
        default=(
            str(settings.live_evidence_db_path)
            if settings.live_evidence_db_path.is_file()
            else ""
        ),
    )
    parser.add_argument(
        "--incsr-db",
        default=(
            str(settings.incsr_vault_db_path)
            if settings.incsr_vault_db_path.is_file()
            else ""
        ),
    )
    parser.add_argument(
        "--llm-mode",
        choices=[m.value for m in LlmExecutionMode],
        default=LlmExecutionMode.OFFLINE.value,
    )
    parser.add_argument("--llm-base-url", default=settings.local_llm_base_url)
    parser.add_argument("--llm-model", default=settings.local_llm_model)
    parser.add_argument("--title", default="")
    parser.add_argument("--out", default="")
    parser.add_argument("--out-json", default="")
    args = parser.parse_args(argv)

    specs_dir = repo_root / "config" / "specs"
    specs_by_id = (
        {sp.section_id: sp for sp in load_taxonomy_specs(specs_dir)}
        if specs_dir.is_dir()
        else None
    )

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

        seed_dir = repo_root / "data" / "seeders"
        fatf_mon_json = seed_dir / "fatf_monitoring_status.json"
        live_db_target = args.live_db or (":memory:" if fatf_mon_json.is_file() else "")

        with AuthorityLedgerStore(args.ledger_db) as ledger:
            _seed_standard_ledger(ledger, seed_dir)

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


def verify_bundle_main(argv: Sequence[str] | None = None) -> None:
    """
    Entrypoint for `fincrime-verify` / `scripts/verify_audit_bundle.py`.

    Requires zero SQLite databases and exits with status `0` on `VERIFIED_PASS` or `2` on
    `VERIFICATION_FAILED`.
    """
    parser = argparse.ArgumentParser(
        description="Standalone offline MRM & cryptographic verifier for JSON Audit Bundles and Portfolio Benchmarks"
    )
    parser.add_argument(
        "json_paths",
        nargs="+",
        help="One or more JSON Audit Bundle (*_bundle.json) or Portfolio Benchmark (*.json) paths to verify",
    )
    parser.add_argument(
        "--markdown",
        default="",
        help="Optional companion Markdown deliverable path to verify against header.deliverable_sha256",
    )
    parser.add_argument(
        "--no-auto-markdown",
        action="store_true",
        help="Disable automatic pairing of *_bundle.json with sibling *_dossier.md files",
    )
    parser.add_argument("--out", default="", help="Optional output path for Markdown Verification Certificate")
    parser.add_argument("--out-json", default="", help="Optional output path for JSON Verification Report")
    args = parser.parse_args(argv)

    if args.markdown and len(args.json_paths) > 1:
        parser.error("--markdown can only be specified when verifying a single JSON bundle.")

    if len(args.json_paths) == 1:
        report = verify_json_artifact_file(
            args.json_paths[0],
            markdown_path=args.markdown or None,
            auto_pair_markdown=(not args.no_auto_markdown and not args.markdown),
        )
        all_passed = report.overall_passed
        md_out = report.to_markdown()
        json_out = report.to_json(indent=2)
    else:
        all_passed, reports = verify_artifact_batch(
            args.json_paths,
            auto_pair_markdown=(not args.no_auto_markdown),
        )
        md_out = "\n---\n\n".join(r.to_markdown().rstrip() for r in reports) + "\n"
        batch_dict = {
            "schema_version": VERIFICATION_REPORT_SCHEMA_VERSION,
            "overall_passed": all_passed,
            "verdict": "VERIFIED_PASS" if all_passed else "VERIFICATION_FAILED",
            "artifact_count": len(reports),
            "reports": [r.to_dict() for r in reports],
        }
        json_out = json.dumps(batch_dict, indent=2, ensure_ascii=False) + "\n"

    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(md_out, encoding="utf-8")
    if args.out_json:
        out_jp = Path(args.out_json)
        out_jp.parent.mkdir(parents=True, exist_ok=True)
        out_jp.write_text(json_out, encoding="utf-8")

    print(md_out, end="")
    if not all_passed:
        raise SystemExit(2)


def inspect_preflight_main(argv: Sequence[str] | None = None) -> None:
    """Entrypoint for `fincrime-preflight` / `scripts/inspect_country_preflight.py`."""
    repo_root = _resolve_workspace_root()
    settings = Settings.from_env(dotenv_path=repo_root / ".env")
    parser = argparse.ArgumentParser(
        description="Compile deterministic Step-0 Country Pre-Flight Dossier (Zero-LLM)"
    )
    parser.add_argument(
        "jurisdiction",
        help="ISO-2 ('MT'), ISO-3 ('MLT'), subdivision ('AE-DU'), or country name ('Malta')",
    )
    parser.add_argument(
        "--metrics",
        default="IO.5,IO.6,R.10,R.24,R.29",
        help="Comma-separated FATF metrics to stitch verbatim evidence for (default: IO.5,IO.6,R.10,R.24,R.29)",
    )
    parser.add_argument("--min-date", default="")
    parser.add_argument("--ledger-db", default=":memory:")
    parser.add_argument(
        "--fatf-db",
        default=str(settings.fatf_rag_db_path) if settings.fatf_rag_db_path else "",
    )
    parser.add_argument(
        "--indices-db",
        default=(
            str(settings.indices_vault_db_path)
            if settings.indices_vault_db_path.is_file()
            else ""
        ),
    )
    args = parser.parse_args(argv)
    target_metrics = [m.strip() for m in args.metrics.split(",") if m.strip()]

    with AuthorityLedgerStore(args.ledger_db) as store:
        if not store.list_sources():
            _seed_standard_ledger(store, repo_root / "data" / "seeders")

        vault = FatfVaultClient(args.fatf_db, read_only=True) if args.fatf_db else None
        idx_vault = (
            IndicesVaultStore(args.indices_db, read_only=True) if args.indices_db else None
        )
        try:
            resolver = PreflightTruthResolver(
                ledger_store=store,
                fatf_vault=vault,
                indices_vault=idx_vault,
            )
            dossier = resolver.build_country_dossier(
                args.jurisdiction,
                min_pub_date=args.min_date or None,
            )

            title_name = dossier.jurisdiction_name or dossier.requested_code
            print(
                f"# Step-0 Pre-Flight Ground-Truth Dossier: {title_name} "
                f"(`{dossier.canonical_iso2}` / `{dossier.iso3 or 'N/A'}`)\n"
            )
            print("## Table 1: Institutional Posture & Domestic Tier-1 Authorities")
            print("| Field | Deterministic Value | Provenance |")
            print("| :--- | :--- | :--- |")
            print(
                f"| Assessing Body & Active Round | `{dossier.assessing_body or 'N/A'}` · "
                f"Methodology `{dossier.active_methodology_year or 'N/A'}` "
                f"(available: `{list(dossier.available_methodology_years)}`) | `fatf_rag.db :: ratings_truth` |"
            )
            print(
                f"| FATF High-Water Mark & Sync Delta | `{dossier.fatf_high_water_mark_date or 'N/A'}` · "
                f"Web delta needed on `{len(dossier.metrics_requiring_web_delta)}` metrics "
                f"{list(dossier.metrics_requiring_web_delta)} | `fatf_rag.db :: corpus_sync_audit` |"
            )
            if dossier.domestic_fius:
                for fiu in dossier.domestic_fius:
                    note = f" *({fiu.status_note})*" if fiu.status_note else ""
                    print(
                        f"| National FIU (`T1 · DOMESTIC`) | **{fiu.agency_name}**{note} (`{fiu.domain}`) | "
                        f"`{fiu.vouched_by_source_id}` |"
                    )
            else:
                print(
                    "| National FIU (`T1 · DOMESTIC`) | *Not in Egmont URL roster (use R.29 chunk)* | `EGMONT-ROSTER` |"
                )

            for cb in dossier.domestic_central_banks:
                print(
                    f"| Central Bank (`T1 · DOMESTIC`) | **{cb.agency_name}** (`{cb.domain}`) | "
                    f"`{cb.vouched_by_source_id}` |"
                )
            print()

            if vault is not None and dossier.iso3 is not None and target_metrics:
                print("## Table 2: Deterministic FATF Metric Resolution & Stitched Evidence IDs")
                print(
                    "| Metric | Rating | Effective Date & Report | Trajectory (`MER -> FUR`) | Sync Status | Stitched Evidence IDs |"
                )
                print("| :--- | :--- | :--- | :--- | :--- | :--- |")
                evidence_rows = []
                for m_raw in target_metrics:
                    pkt = vault.fetch_stitched_evidence_packet(
                        dossier.iso3, m_raw, max_primary_chunks=2
                    )
                    t = pkt.truth
                    traj_str = (
                        " -> ".join(
                            f"{s.rating} ({s.report_type} {s.report_date[:7]})"
                            for s in pkt.trajectory
                        )
                        or "N/A"
                    )
                    ev_ids = ", ".join(f"`{c.evidence_id}`" for c in pkt.chunks) or "`NONE`"
                    if t is not None:
                        print(
                            f"| `{pkt.metric_id}` | **`{t.current_rating}`** | "
                            f"`{t.last_updated_date}` (`{t.last_updated_report_type}`) | "
                            f"{traj_str} | `{t.sync_status}` | {ev_ids} |"
                        )
                    else:
                        print(f"| `{pkt.metric_id}` | `N/A` | `N/A` | {traj_str} | `MISSING` | {ev_ids} |")
                    evidence_rows.extend(pkt.chunks)
                print()

                if evidence_rows:
                    print("## Table 3: Verbatim Tier-0 Evidence Audit Sample")
                    print("| Evidence ID | Header & Page Anchor | Role | Supersedes Lineage | Verbatim Preview |")
                    print("| :--- | :--- | :--- | :--- | :--- |")
                    seen_ev = set()
                    for ch in evidence_rows:
                        if ch.evidence_id in seen_ev:
                            continue
                        seen_ev.add(ch.evidence_id)
                        role = (
                            "CONCLUSION"
                            if ch.is_conclusion_anchor
                            else ("NEIGHBOR" if ch.is_neighbor_expansion else "PRIMARY")
                        )
                        lin = (
                            ", ".join(f"`EV-FATF-{s}`" for s in ch.superseded_lineage_ids)
                            if ch.superseded_lineage_ids
                            else "—"
                        )
                        preview = " ".join(ch.raw_body.split())[:140].replace("|", "\\|")
                        print(
                            f"| `{ch.evidence_id}` | `{ch.micro_header}` (p. {ch.page_start}–{ch.page_end}) | "
                            f"`{role}` | {lin} | *{preview}...* |"
                        )
                    print()

            if idx_vault is not None and dossier.active_index_observations:
                print("## Table 2b: Deterministic Risk & Governance Indices (`EV-IDX-*`)")
                print(
                    "| Index | Indicator | Current Value | Polarity | Multi-Vintage Trajectory | Cell Anchor & Evidence ID |"
                )
                print("| :--- | :--- | :--- | :--- | :--- | :--- |")
                highlight_ids = {
                    "criminality_avg",
                    "financial_crimes",
                    "resilience_avg",
                    "anti_money_laundering",
                    "state_embedded_actors",
                    "cpi_score",
                    "basel_overall_score",
                    "fsi_secrecy_score",
                }
                shown = [
                    o for o in dossier.active_index_observations if o.indicator_id in highlight_ids
                ] or list(dossier.active_index_observations[:8])
                for obs in shown:
                    traj = idx_vault.get_indicator_trajectory(
                        dossier.parent_iso2, obs.index_id, obs.indicator_id
                    )
                    traj_str = " -> ".join(f"{t.numeric_value:.2f} ({t.vintage_year})" for t in traj)
                    print(
                        f"| `{obs.index_id}` | {obs.indicator_label} | **`{obs.numeric_value:.2f}`** "
                        f"/ `{obs.scale_max:g}` | `{obs.polarity.value}` | {traj_str} | "
                        f"`{obs.cell_anchor}` · `{obs.evidence_id}` |"
                    )
                print()

            print(f"## Table 4: Pre-Indexed External Catalog Leads ({len(dossier.catalog_leads)} URLs)")
            print("| Source ID | Vintage | Type | URL |")
            print("| :--- | :--- | :--- | :--- |")
            for lead in dossier.catalog_leads[:10]:
                print(
                    f"| `{lead.source_id}` | `{lead.detected_year or 'N/A'}` | `{lead.content_type}` | `{lead.url}` |"
                )
        finally:
            if vault is not None:
                vault.close()
            if idx_vault is not None:
                idx_vault.close()
