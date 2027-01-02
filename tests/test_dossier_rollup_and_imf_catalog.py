"""
Portable unit tests for Milestones M12 & M13 (`UD-026`):
  - M12: Unified Multi-Section Country Risk Dossier Rollup (`Table 0` executive summary matrix,
    per-section `Table A.1..A.N`, and deduplicated `Master Table B`, `Master Table C`, and
    `Master Table D`), plus unhinted zero-trigger live-slice isolation.
  - M13: Deterministic IMF Article IV (`IMF-A4`) & Financial Sector Assessment Program /
    Basel Core Principles (`IMF-FSAP-BCP`) Crossref `ISSN 1934-7685` (`10.5089`) cataloger,
    constituent-territory ISO resolution, multi-track FSAP supersession, and orchestrator resolution.
"""

from __future__ import annotations

import json
from pathlib import Path

from fincrime_research.ingestion import LiveEvidenceStore
from fincrime_research.ledger import (
    AuthorityLedgerStore,
    FetchResult,
    fetch_imf_crossref_catalog,
    ingest_imf_catalog_snapshots,
    ingest_imf_report_file,
    load_imf_snapshot_json,
    parse_imf_crossref_items,
    register_imf_catalog_in_store,
    save_imf_snapshot_json,
    seed_imf_snapshot,
    seed_v03_ledger,
)
from fincrime_research.models import (
    ProvenanceEdge,
    ProvenanceRelation,
    SlotVerdict,
)
from fincrime_research.orchestrator import SectionResearchOrchestrator
from fincrime_research.specs import load_subject_map_yaml, load_taxonomy_specs
from fincrime_research.validation import (
    EvidenceLedgerRow,
    FourGateValidator,
    RejectionAuditRow,
    ResolvedSectionDeliverable,
    SectionMatrixRow,
    ValidationFailureCode,
    compile_country_dossier,
)
from fincrime_research.vault import PreflightTruthResolver

REPO_ROOT = Path(__file__).resolve().parents[1]
SPECS_DIR = REPO_ROOT / "config" / "specs"
SEEDERS_DIR = REPO_ROOT / "data" / "seeders"


def test_m12_compile_country_dossier_deduplicates_master_evidence_and_provenance() -> None:
    specs = load_taxonomy_specs(SPECS_DIR, include_baselines=True, include_fincen_priorities=True)
    spec_1 = specs[0]
    spec_2 = specs[2]  # fincen_corruption

    shared_ev = EvidenceLedgerRow(
        evidence_id="EV-IDX-WB-WGI:PA:2025:control_of_corruption",
        source_and_tier="WB-WGI (`indices_vault.db`) · T2",
        doc_date="2025",
        location_anchor="WB-WGI!PA:2025",
        verbatim_span="Panama | Control of Corruption: -0.54",
        gate_verdicts="A:T2 · B:CELL_ANCHOR · C:ACTIVE · D:ZERO_LLM_TRUTH",
    )
    sec1_only_ev = EvidenceLedgerRow(
        evidence_id="EV-FATF-PAN_2018_MER_R29_005",
        source_and_tier="GAFILAT MER (`fatf_rag.db`) · T1",
        doc_date="2019-08-01",
        location_anchor="R.29 (p. 112-114)",
        verbatim_span="Panama's UAF operates as an autonomous administrative FIU.",
        gate_verdicts="A:T1 · B:VERBATIM · C:ACTIVE · D:ZERO_LLM_TRUTH",
    )
    sec2_only_ev = EvidenceLedgerRow(
        evidence_id="EV-WEB-OECD-WGB_abc123",
        source_and_tier="OECD-WGB (`live_evidence.db`) · T1",
        doc_date="2024-06-01",
        location_anchor="Phase 4 (L1-L8)",
        verbatim_span="Evaluated at Phase 4 foreign bribery monitoring.",
        gate_verdicts="A:T1 · B:VERBATIM · C:ACTIVE · D:ENTAILS",
    )

    shared_sup_edge = ProvenanceEdge(
        slot_id="wb_wgi_slot",
        from_evidence_id="EV-IDX-WB-WGI:PA:2025:control_of_corruption",
        relation=ProvenanceRelation.SUPERSEDES,
        to_evidence_id="EV-IDX-WB-WGI:PA:2024:control_of_corruption",
        detail="WB-WGI 2025 supersedes 2024 vintage",
    )
    contra_edge = ProvenanceEdge(
        slot_id="contested_slot",
        from_evidence_id="EV-WEB-OECD-WGB_abc123",
        relation=ProvenanceRelation.CONTRADICTS,
        to_evidence_id="EV-FATF-PAN_2018_MER_R29_005",
        detail="Opposing statutory/operational status markers",
    )

    deliv_1 = ResolvedSectionDeliverable(
        jurisdiction_label="Panama (PA)",
        section_spec=spec_1,
        matrix_rows=(
            SectionMatrixRow(
                slot_id="r29_fiu_tc_rating",
                required_subject="FIU rating",
                validated_fact_claim="Rated C on R.29 [WEB_DELTA_REQUIRED: sync_status=OUT_OF_SYNC post-2019-08-01]",
                effective_as_of="2019-08-01",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-FATF-PAN_2018_MER_R29_005`",
            ),
            SectionMatrixRow(
                slot_id="wb_wgi_slot",
                required_subject="WGI governance",
                validated_fact_claim="Control of Corruption: -0.54",
                effective_as_of="2025",
                tier_and_lens="T2 · GLOBAL",
                verdict=SlotVerdict.PROVEN_ABSENCE,
                evidence_ids_display="`EV-IDX-WB-WGI:PA:2025:control_of_corruption`",
            ),
        ),
        evidence_rows=(sec1_only_ev, shared_ev),
        rejection_rows=(
            RejectionAuditRow(
                slot_id="r29_fiu_tc_rating",
                evidence_id="EV-WEB-OLD_001",
                failure_code=ValidationFailureCode.STALE_PUBLICATION_DATE,
                detail="2019 < 2023-01-01",
            ),
        ),
        provenance_edges=(shared_sup_edge,),
    )

    deliv_2 = ResolvedSectionDeliverable(
        jurisdiction_label="Panama (PA)",
        section_spec=spec_2,
        matrix_rows=(
            SectionMatrixRow(
                slot_id="wb_wgi_slot",
                required_subject="WGI corruption",
                validated_fact_claim="Control of Corruption: -0.54",
                effective_as_of="2025",
                tier_and_lens="T2 · GLOBAL",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-IDX-WB-WGI:PA:2025:control_of_corruption`",
            ),
            SectionMatrixRow(
                slot_id="contested_slot",
                required_subject="Contested bribery enforcement",
                validated_fact_claim="[EV-FATF] A | VS | [EV-WEB] B",
                effective_as_of="2024-06",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.CONTESTED,
                evidence_ids_display="`EV-FATF-PAN_2018_MER_R29_005`, `EV-WEB-OECD-WGB_abc123`",
            ),
            SectionMatrixRow(
                slot_id="gap_slot",
                required_subject="Missing slot",
                validated_fact_claim="No candidate claim passed all 4 validation gates across vetted leads.",
                effective_as_of="N/A",
                tier_and_lens="T1+ REQUIRED",
                verdict=SlotVerdict.UNPUBLISHED_GAP,
                evidence_ids_display="—",
            ),
        ),
        evidence_rows=(shared_ev, sec1_only_ev, sec2_only_ev),
        rejection_rows=(),
        provenance_edges=(shared_sup_edge, contra_edge),
    )

    dossier = compile_country_dossier(
        (deliv_1, deliv_2),
        min_pub_date="2023-01-01",
    )

    # 5 raw section evidence rows collapse to 3 unique master evidence anchors
    assert dossier.raw_evidence_row_count == 5
    assert len(dossier.master_evidence_rows) == 3
    assert [e.evidence_id for e in dossier.master_evidence_rows] == [
        "EV-FATF-PAN_2018_MER_R29_005",
        "EV-IDX-WB-WGI:PA:2025:control_of_corruption",
        "EV-WEB-OECD-WGB_abc123",
    ]

    # Shared supersession edge collapses to 1 row listing both referencing section::slot_id entries
    assert len(dossier.master_provenance_edges) == 2
    sup_master = dossier.master_provenance_edges[0]
    assert sup_master.relation == ProvenanceRelation.SUPERSEDES
    assert sup_master.slot_refs == (
        f"{spec_1.section_id}::wb_wgi_slot",
        f"{spec_2.section_id}::wb_wgi_slot",
    )

    # Rollup counts match exact per-section verdicts and web_delta flags
    assert dossier.rollup_rows[0].resolved_count == 1
    assert dossier.rollup_rows[0].proven_absence_count == 1
    assert dossier.rollup_rows[0].web_delta_flag_count == 1
    assert dossier.rollup_rows[1].contested_count == 1
    assert dossier.rollup_rows[1].unpublished_gap_count == 1

    md = dossier.to_markdown()
    assert "## Table 0: Executive Country Risk Rollup Matrix" in md
    assert "### Table A.1:" in md
    assert "### Table A.2:" in md
    assert "## Master Table B: Deduplicated Evidence Audit Ledger" in md
    assert "## Master Table C: Consolidated Rejected / Superseded Candidate Audit Log" in md
    assert "## Master Table D: Consolidated Provenance & Contradiction Graph" in md
    assert f"`{spec_1.section_id}::r29_fiu_tc_rating`" in md
    assert md.count("\n| `EV-IDX-WB-WGI:PA:2025:control_of_corruption` |") == 1


def test_m13_imf_crossref_parser_territories_and_fsap_track_supersession() -> None:
    sample_items = [
        # 1. Sub-article fragment (.002.a001) -> must be ignored
        {
            "DOI": "10.5089/9798229068598.002.a001",
            "title": ["Hungary: 2026 Article IV Consultation-Press Release; Staff Report"],
            "published": {"date-parts": [[2026, 12]]},
        },
        # 2. Standalone Selected Issues paper -> must be ignored for IMF-A4
        {
            "DOI": "10.5089/9798400271786.002",
            "title": ["Kingdom of the Netherlands–The Netherlands"],
            "subtitle": ["2024 Article IV Consultation-Selected Issues"],
            "published": {"date-parts": [[2024, 4]]},
            "resource": {
                "primary": {
                    "URL": "https://elibrary.imf.org/view/journals/002/2024/086/002.2024.issue-086-en.xml?cid=123"
                }
            },
        },
        # 3. Constituent territory titles: Hong Kong SAR -> HK (NOT CN), Aruba -> AW (NOT NL)
        {
            "DOI": "10.5089/9798400241116.002",
            "title": ["People's Republic of China—Hong Kong Special Administrative Region"],
            "subtitle": ["2024 Article IV Consultation-Press Release; and Staff Report"],
            "published": {"date-parts": [[2024, 5, 29]]},
            "resource": {
                "primary": {
                    "URL": "https://elibrary.imf.org/view/journals/002/2024/141/002.2024.issue-141-en.xml?cid=550"
                }
            },
        },
        {
            "DOI": "10.5089/9798400242229.002",
            "title": ["Kingdom of the Netherlands–Aruba"],
            "subtitle": ["2023 Article IV Consultation-Press Release; Staff Report"],
            "published": {"date-parts": [[2023, 6, 12]]},
            "resource": {
                "primary": {
                    "URL": "https://elibrary.imf.org/view/journals/002/2023/205/002.2023.issue-205-en.xml"
                }
            },
        },
        # 4. Non-ISO regional monetary union -> must be skipped
        {
            "DOI": "10.5089/9798400243332.002",
            "title": ["Eastern Caribbean Currency Union"],
            "subtitle": ["2024 Discussion on Common Policies of Member Countries-Staff Report"],
            "published": {"date-parts": [[2024, 4]]},
        },
        # 5. Panama Article IV vintage chain (2020 -> 2023 -> 2024 -> 2025) with max_a4_vintages=2
        {
            "DOI": "10.5089/9781513510001.002",
            "title": ["Panama: 2020 Article IV Consultation-Staff Report"],
            "published": {"date-parts": [[2020, 3]]},
        },
        {
            "DOI": "10.5089/9798400210002.002",
            "title": ["Panama"],
            "subtitle": ["2023 Article IV Consultation-Press Release; Staff Report"],
            "published": {"date-parts": [[2023, 2, 15]]},
            "resource": {
                "primary": {
                    "URL": "https://elibrary.imf.org/view/journals/002/2023/091/002.2023.issue-091-en.xml?cid=9"
                }
            },
        },
        {
            "DOI": "10.5089/9798400280003.002",
            "title": ["Panama"],
            "subtitle": ["2024 Article IV Consultation-Press Release; and Staff Report"],
            "published": {"date-parts": [[2024, 6, 20]]},
            "resource": {
                "primary": {
                    "URL": "https://elibrary.imf.org/view/journals/002/2024/175/002.2024.issue-175-en.xml?cid=10"
                }
            },
        },
        # 6. Panama FSAP multi-deliverable cycle: older 2016 FSSA superseded by 2024 FSSA,
        #    while 2024 BCP DAR and 2024 AML/CFT Technical Note remain simultaneously ACTIVE!
        {
            "DOI": "10.5089/9781475511111.002",
            "title": ["Panama"],
            "subtitle": ["Financial System Stability Assessment"],
            "published": {"date-parts": [[2016, 5]]},
            "resource": {
                "primary": {
                    "URL": "https://elibrary.imf.org/view/journals/002/2016/120/002.2016.issue-120-en.xml"
                }
            },
        },
        {
            "DOI": "10.5089/9798400284755.002",
            "title": ["Panama"],
            "subtitle": ["Financial Sector Assessment Program-Financial System Stability Assessment"],
            "published": {"date-parts": [[2024, 7, 18]]},
            "resource": {
                "primary": {
                    "URL": "https://elibrary.imf.org/view/journals/002/2024/233/002.2024.issue-233-en.xml?cid=55"
                }
            },
        },
        {
            "DOI": "10.5089/9798400284762.002",
            "title": ["Panama"],
            "subtitle": [
                "Financial Sector Assessment Program - Technical Note on Anti-Money Laundering and Combating the Financing of Terrorism (AML/CFT)"
            ],
            "published": {"date-parts": [[2024, 7, 19]]},
            "resource": {
                "primary": {
                    "URL": "https://elibrary.imf.org/view/journals/002/2024/234/002.2024.issue-234-en.xml?cid=56"
                }
            },
        },
        {
            "DOI": "10.5089/9798400284779.002",
            "title": ["Panama"],
            "subtitle": [
                "Financial Sector Assessment Program-Detailed Assessment of Observance-Basel Core Principles for Effective Banking Supervision"
            ],
            "published": {"date-parts": [[2024, 7, 20]]},
            "resource": {
                "primary": {
                    "URL": "https://elibrary.imf.org/view/journals/002/2024/235/002.2024.issue-235-en.xml"
                }
            },
        },
    ]

    records = parse_imf_crossref_items(sample_items, max_a4_vintages_per_country=2)
    isos = {r.jurisdiction_iso2 for r in records}
    assert isos == {"HK", "AW", "PA"}

    # Verify query tracking parameter (?cid=...) stripped from canonical elibrary URLs
    hk_rec = next(r for r in records if r.jurisdiction_iso2 == "HK")
    assert hk_rec.canonical_url == (
        "https://elibrary.imf.org/view/journals/002/2024/141/002.2024.issue-141-en.xml"
    )
    assert hk_rec.report_number == "2024/141"

    # Verify Panama Article IV pruning (top 2 retained: 2023 superseded, 2024 active; no dangling pointer on 2023)
    pa_a4 = [r for r in records if r.jurisdiction_iso2 == "PA" and r.source_id == "IMF-A4"]
    assert len(pa_a4) == 2
    assert pa_a4[0].pub_year == 2023
    assert pa_a4[0].is_superseded is True
    assert pa_a4[0].supersedes_report_id is None
    assert pa_a4[1].pub_year == 2024
    assert pa_a4[1].is_superseded is False
    assert pa_a4[1].supersedes_report_id == pa_a4[0].report_id

    # Verify Panama FSAP multi-deliverable supersession: 2016 FSSA superseded, all 3 2024 deliverables ACTIVE
    pa_fsap = [r for r in records if r.jurisdiction_iso2 == "PA" and r.source_id == "IMF-FSAP-BCP"]
    assert len(pa_fsap) == 4
    active_fsap_kinds = {r.report_kind for r in pa_fsap if not r.is_superseded}
    assert active_fsap_kinds == {"FSSA", "FSAP_AML_INTEGRITY", "BCP_ASSESSMENT"}
    old_fssa = next(r for r in pa_fsap if r.pub_year == 2016)
    new_fssa = next(r for r in pa_fsap if r.pub_year == 2024 and r.report_kind == "FSSA")
    assert old_fssa.is_superseded is True
    assert new_fssa.supersedes_report_id == old_fssa.report_id


def test_m13_imf_cursor_pagination_ingestion_and_orchestrator_resolution(tmp_path: Path) -> None:
    calls: list[str] = []

    def fake_crossref_fetcher(url: str) -> FetchResult:
        calls.append(url)
        if "cursor=%2A" in url:
            body = {
                "message": {
                    "next-cursor": "CURSOR_PAGE_2",
                    "items": [
                        {
                            "DOI": "10.5089/9798400280003.002",
                            "title": ["Panama"],
                            "subtitle": ["2024 Article IV Consultation-Press Release; and Staff Report"],
                            "published": {"date-parts": [[2024, 6, 20]]},
                            "resource": {
                                "primary": {
                                    "URL": "https://elibrary.imf.org/view/journals/002/2024/175/002.2024.issue-175-en.xml"
                                }
                            },
                        }
                    ],
                }
            }
        else:
            body = {
                "message": {
                    "next-cursor": "CURSOR_PAGE_2",
                    "items": [
                        {
                            "DOI": "10.5089/9798400284762.002",
                            "title": ["Panama"],
                            "subtitle": [
                                "Financial Sector Assessment Program - Technical Note on Anti-Money Laundering and Combating the Financing of Terrorism (AML/CFT)"
                            ],
                            "published": {"date-parts": [[2024, 7, 19]]},
                            "resource": {
                                "primary": {
                                    "URL": "https://elibrary.imf.org/view/journals/002/2024/234/002.2024.issue-234-en.xml"
                                }
                            },
                        }
                    ],
                }
            }
        return FetchResult(
            requested_url=url,
            final_url=url,
            status=200,
            body=json.dumps(body).encode("utf-8"),
        )

    records = fetch_imf_crossref_catalog(
        rows_per_page=1,
        max_pages=3,
        fetcher=fake_crossref_fetcher,
    )
    assert len(calls) == 2
    assert len(records) == 2

    snap_json = tmp_path / "imf_country_reports.json"
    save_imf_snapshot_json(records, snap_json)
    reloaded = load_imf_snapshot_json(snap_json)
    assert reloaded == records

    with AuthorityLedgerStore(":memory:") as ledger, LiveEvidenceStore(":memory:") as live_store:
        seed_v03_ledger(ledger)
        upserted = seed_imf_snapshot(ledger, snap_json)
        assert upserted == 3  # 2 report landing URLs + 1 imf.org/en/Countries/PAN hub

        snaps_n, slices_n = ingest_imf_catalog_snapshots(live_store, reloaded)
        assert snaps_n == 2
        assert slices_n >= 2

        # Also verify offline full-text IMF report file ingestion
        md_report = tmp_path / "panama_bcp_2024.md"
        md_report.write_text(
            "## Basel Core Principles Assessment\n\n"
            "The Superintendency of Banks of Panama strengthened risk-based AML/CFT on-site inspections in 2024.\n",
            encoding="utf-8",
        )
        file_slices = ingest_imf_report_file(
            live_store,
            md_report,
            jurisdiction_code_or_name="PA",
            source_id="IMF-FSAP-BCP",
            pub_date="2024-07-20",
            canonical_url="https://elibrary.imf.org/view/journals/002/2024/235/002.2024.issue-235-en.xml",
        )
        assert file_slices >= 1

        # Verify fiu_and_aml_supervision resolves both IMF-FSAP-BCP and IMF-A4 slots cleanly
        fiu_spec = load_subject_map_yaml(SPECS_DIR / "fiu_and_aml_supervision.yaml")
        resolver = PreflightTruthResolver(ledger_store=ledger)
        validator = FourGateValidator(ledger_store=ledger)
        orch = SectionResearchOrchestrator(
            preflight_resolver=resolver,
            validator=validator,
            live_store=live_store,
        )
        dossier = orch.run_country_dossier("PA", specs=(fiu_spec,), min_pub_date="2024-01-01")
        rows_by_slot = {r.slot_id: r for r in dossier.section_deliverables[0].matrix_rows}

        assert rows_by_slot["imf_fsap_bcp_supervisory_posture"].verdict == SlotVerdict.RESOLVED
        assert "T1 · GLOBAL" == rows_by_slot["imf_fsap_bcp_supervisory_posture"].tier_and_lens
        assert rows_by_slot["imf_article_iv_surveillance_posture"].verdict == SlotVerdict.RESOLVED
        assert "Article IV" in rows_by_slot["imf_article_iv_surveillance_posture"].validated_fact_claim
