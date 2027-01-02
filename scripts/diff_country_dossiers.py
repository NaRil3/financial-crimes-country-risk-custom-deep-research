#!/usr/bin/env python3
"""
Run-to-Run Country Risk Dossier Delta & JSON Audit Bundle Exporter CLI (`UD-030`, Milestone M17).

Examples:
    # 1. List persisted AuditSpineStore runs (optionally filtered by country):
    python3 scripts/diff_country_dossiers.py --audit-db audit_spine.db --list-runs --jurisdiction PA

    # 2. Export a single persisted AuditSpineStore run to a SHA-256-attested JSON Audit Bundle:
    python3 scripts/diff_country_dossiers.py --audit-db audit_spine.db --export-run RUN-... --out-json pa_bundle.json

    # 3. Compare the latest two persisted runs for a jurisdiction:
    python3 scripts/diff_country_dossiers.py --audit-db audit_spine.db --jurisdiction PA

    # 4. Compare two explicit run IDs or two portable JSON Audit Bundle files:
    python3 scripts/diff_country_dossiers.py --audit-db audit_spine.db --base-run RUN-A --target-run RUN-B
    python3 scripts/diff_country_dossiers.py --base-json pa_2025.json --target-json pa_2027.json --out delta.md --out-json delta.json
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.specs import load_taxonomy_specs
from fincrime_research.validation import (
    AuditSpineStore,
    diff_audit_bundles,
    diff_audit_spine_runs,
    diff_latest_jurisdiction_runs,
    load_audit_bundle_json,
)


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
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
    parser.add_argument(
        "--list-runs",
        action="store_true",
        help="List persisted runs in --audit-db (optionally filtered by --jurisdiction) and exit",
    )
    parser.add_argument(
        "--export-run",
        default="",
        help="Export a single persisted run_id from --audit-db as a JSON Audit Bundle (writes to --out-json or stdout)",
    )
    parser.add_argument(
        "--jurisdiction",
        default="",
        help="ISO-2 ('PA'), ISO-3 ('PAN'), or country name to filter --list-runs or diff the latest two runs",
    )
    parser.add_argument(
        "--base-run",
        default="",
        help="Older/baseline run_id in --audit-db",
    )
    parser.add_argument(
        "--target-run",
        default="",
        help="Newer/target run_id in --audit-db",
    )
    parser.add_argument(
        "--base-json",
        default="",
        help="Path to baseline JSON Audit Bundle file (verified via payload_sha256)",
    )
    parser.add_argument(
        "--target-json",
        default="",
        help="Path to target JSON Audit Bundle file (verified via payload_sha256)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=25,
        help="Maximum runs displayed with --list-runs (default: 25)",
    )
    parser.add_argument(
        "--out",
        default="",
        help="Optional output file path for Markdown Delta Report",
    )
    parser.add_argument(
        "--out-json",
        default="",
        help="Optional output file path for structured JSON Delta Report (or exported JSON Audit Bundle with --export-run)",
    )
    args = parser.parse_args()

    specs_dir = REPO_ROOT / "config" / "specs"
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


if __name__ == "__main__":
    main()
