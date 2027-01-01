#!/usr/bin/env python3
"""
Zero-LLM Step-0 Pre-Flight Country Risk Dossier CLI (`UD-002`, `UD-013`).

Joins `AuthorityLedgerStore` (Egmont FIUs, BIS Central Banks, OC Index 193-country catalog,
and harvested sitemap URLs) with read-only `fatf_rag.db` (`ratings_truth`, `ratings_history`,
`corpus_sync_audit`, and stitched `EV-FATF-*` chunks) into interlocked Markdown tables.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.ledger import (
    AuthorityLedgerStore,
    register_ocindex_inventory_in_store,
    seed_bis_central_bank_snapshot,
    seed_egmont_fiu_snapshot,
    seed_v03_ledger,
)
from fincrime_research.vault import FatfVaultClient, PreflightTruthResolver


def _ensure_seeded(store: AuthorityLedgerStore, seeders_dir: Path) -> None:
    if not store.list_sources():
        seed_v03_ledger(store)
        oci_file = seeders_dir / "ocindex_countries.json"
        if oci_file.is_file():
            oci_data = json.loads(oci_file.read_text(encoding="utf-8"))
            register_ocindex_inventory_in_store(store, oci_data["countries"])
        eg_file = seeders_dir / "egmont_fiu_roster.json"
        if eg_file.is_file():
            seed_egmont_fiu_snapshot(store, eg_file)
        bis_file = seeders_dir / "bis_central_banks.json"
        if bis_file.is_file():
            seed_bis_central_bank_snapshot(store, bis_file)


def main() -> None:
    settings = Settings.from_env(dotenv_path=REPO_ROOT / ".env")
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
    parser.add_argument(
        "--min-date",
        default="",
        help="Optional oldest acceptable publication date (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--ledger-db",
        default=":memory:",
        help="Authority Ledger SQLite DB path (default: :memory: seeded from data/seeders)",
    )
    parser.add_argument(
        "--fatf-db",
        default=str(settings.fatf_rag_db_path) if settings.fatf_rag_db_path else "",
        help="Read-only path to fatf_rag.db (default: FATF_RAG_DB_PATH env var)",
    )
    args = parser.parse_args()

    target_metrics = [m.strip() for m in args.metrics.split(",") if m.strip()]

    with AuthorityLedgerStore(args.ledger_db) as store:
        _ensure_seeded(store, REPO_ROOT / "data" / "seeders")

        vault = FatfVaultClient(args.fatf_db, read_only=True) if args.fatf_db else None
        try:
            resolver = PreflightTruthResolver(ledger_store=store, fatf_vault=vault)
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
                print("| National FIU (`T1 · DOMESTIC`) | *Not in Egmont URL roster (use R.29 chunk)* | `EGMONT-ROSTER` |")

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
                    traj_str = " -> ".join(
                        f"{s.rating} ({s.report_type} {s.report_date[:7]})" for s in pkt.trajectory
                    ) or "N/A"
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


if __name__ == "__main__":
    main()
