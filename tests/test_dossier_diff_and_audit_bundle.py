"""
Portable unit tests for Milestone M17 (`UD-030`, `LD-025`):
  - Machine-verifiable JSON Audit Bundle (`fincrime_audit_bundle.v1`) serialization, `AuditSpineStore`
    export round-trip, `deliverable_sha256` + `payload_sha256` attestation, and tamper detection.
  - Deterministic Run-to-Run Country Dossier Risk Delta Engine (`diff_audit_bundles`,
    `diff_audit_spine_runs`, `diff_latest_jurisdiction_runs`) across FATF rating upgrades/downgrades,
    FATF Plenary Grey/Black-List transitions, polarity-aware index score movements (including
    negative WB-WGI floats), sanctions/advisory additions & count updates, verdict transitions,
    and `EV-*` supersession lineage (`Table Δ0`, `Table ΔA`, `Table ΔB`).
  - End-to-end CLI verification of `scripts/run_section_research.py --out-json` and
    `scripts/diff_country_dossiers.py`.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from fincrime_research.models import (
    AuthorityTier,
    InferenceNode,
    LlmExecutionMode,
    ProvenanceEdge,
    ProvenanceRelation,
    SlotClass,
    SlotVerdict,
    TemporalMode,
)
from fincrime_research.specs.subject_map import (
    ResolutionMechanism,
    SectionTaxonomyCategory,
    SubjectMapSpec,
    SubjectSlotSpec,
)
from fincrime_research.validation import (
    AUDIT_BUNDLE_SCHEMA_VERSION,
    AuditSpineStore,
    EvidenceLedgerRow,
    RejectionAuditRow,
    ResolvedSectionDeliverable,
    RiskDirection,
    SectionMatrixRow,
    SlotChangeKind,
    ValidationFailureCode,
    compile_country_dossier,
    diff_audit_bundles,
    diff_latest_jurisdiction_runs,
    load_audit_bundle_json,
    parse_evidence_ids_display,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _sample_specs() -> tuple[SubjectMapSpec, SubjectMapSpec]:
    control_spec = SubjectMapSpec(
        section_id="fiu_and_aml_supervision",
        version="1.0",
        title="FIU & AML/CFT Supervision",
        purpose="Assess national FIU mandate, FATF Plenary status, and core compliance ratings.",
        taxonomy_category=SectionTaxonomyCategory.FOUNDATIONAL_CONTROL_BASELINE,
        fincen_priority_name=None,
        must_not_cover=(),
        slots=(
            SubjectSlotSpec(
                slot_id="fatf_monitoring_status",
                description="FATF Plenary Grey/Black-List posture",
                required=True,
                slot_class=SlotClass.COMPLIANCE_RATING,
                minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                temporal_mode=TemporalMode.STRICT_RECENCY,
                resolution=ResolutionMechanism.VALIDATED_CLAIM,
            ),
            SubjectSlotSpec(
                slot_id="r24_transparency_rating",
                description="FATF R.24 Technical Compliance Rating",
                required=True,
                slot_class=SlotClass.COMPLIANCE_RATING,
                minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                temporal_mode=TemporalMode.IN_FORCE_VERIFIED,
                resolution=ResolutionMechanism.DETERMINISTIC_FATF_TRUTH,
                fatf_metric="R.24",
            ),
            SubjectSlotSpec(
                slot_id="io5_effectiveness_rating",
                description="FATF IO.5 Effectiveness Rating",
                required=True,
                slot_class=SlotClass.SUPERVISORY_EFFECTIVENESS,
                minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                temporal_mode=TemporalMode.IN_FORCE_VERIFIED,
                resolution=ResolutionMechanism.DETERMINISTIC_FATF_TRUTH,
                fatf_metric="IO.5",
            ),
            SubjectSlotSpec(
                slot_id="fiu_statutory_mandate",
                description="National FIU statutory mandate",
                required=True,
                slot_class=SlotClass.STATUTORY,
                minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                temporal_mode=TemporalMode.IN_FORCE_VERIFIED,
                resolution=ResolutionMechanism.VALIDATED_CLAIM,
            ),
        ),
    )

    priority_spec = SubjectMapSpec(
        section_id="fincen_corruption",
        version="1.0",
        title="FinCEN National Priority: Corruption",
        purpose="Assess domestic/transnational corruption indices, bribery enforcement, and sanctions.",
        taxonomy_category=SectionTaxonomyCategory.FINCEN_NATIONAL_PRIORITY,
        fincen_priority_name="Corruption",
        must_not_cover=(),
        slots=(
            SubjectSlotSpec(
                slot_id="ti_cpi_score",
                description="Transparency International CPI Score",
                required=True,
                slot_class=SlotClass.RISK_INDEX,
                minimum_tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
                temporal_mode=TemporalMode.STRICT_RECENCY,
                resolution=ResolutionMechanism.DETERMINISTIC_INDEX_VAULT,
                index_id="TI-CPI",
                indicator_id="cpi_score",
            ),
            SubjectSlotSpec(
                slot_id="wb_wgi_control_of_corruption",
                description="World Bank WGI Control of Corruption",
                required=True,
                slot_class=SlotClass.RISK_INDEX,
                minimum_tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
                temporal_mode=TemporalMode.STRICT_RECENCY,
                resolution=ResolutionMechanism.DETERMINISTIC_INDEX_VAULT,
                index_id="WB-WGI",
                indicator_id="GOV_WGI_CC.EST",
            ),
            SubjectSlotSpec(
                slot_id="gitoc_state_embedded_actors",
                description="GI-TOC State-Embedded Criminal Actors",
                required=True,
                slot_class=SlotClass.RISK_INDEX,
                minimum_tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
                temporal_mode=TemporalMode.STRICT_RECENCY,
                resolution=ResolutionMechanism.DETERMINISTIC_INDEX_VAULT,
                index_id="GITOC-OCI",
                indicator_id="state_embedded_actors",
            ),
            SubjectSlotSpec(
                slot_id="us_ofac_corruption_sanctions",
                description="US OFAC Global Magnitsky / Corruption Sanctions",
                required=True,
                slot_class=SlotClass.SANCTIONS_DESIGNATION,
                minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                temporal_mode=TemporalMode.STRICT_RECENCY,
                resolution=ResolutionMechanism.VALIDATED_CLAIM,
            ),
            SubjectSlotSpec(
                slot_id="oecd_bribery_enforcement",
                description="OECD Anti-Bribery Enforcement Posture",
                required=True,
                slot_class=SlotClass.SUPERVISORY_EFFECTIVENESS,
                minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                temporal_mode=TemporalMode.STRICT_RECENCY,
                resolution=ResolutionMechanism.VALIDATED_CLAIM,
            ),
        ),
    )
    return control_spec, priority_spec


def test_json_audit_bundle_round_trip_and_tamper_detection(tmp_path: Path) -> None:
    cited, superseded = parse_evidence_ids_display(
        "`EV-FATF-pan_fur4_r24` *(supersedes `EV-FATF-pan_mer_r24`, `EV-FATF-pan_fur1_r24`)*"
    )
    assert cited == ("EV-FATF-pan_fur4_r24",)
    assert superseded == ("EV-FATF-pan_mer_r24", "EV-FATF-pan_fur1_r24")

    ctrl_spec, prio_spec = _sample_specs()
    sec1 = ResolvedSectionDeliverable(
        jurisdiction_label="Panama (PA)",
        section_spec=ctrl_spec,
        matrix_rows=(
            SectionMatrixRow(
                slot_id="fatf_monitoring_status",
                required_subject="FATF Plenary Grey/Black-List posture",
                validated_fact_claim=(
                    "Not listed on FATF High-Risk Jurisdictions ('Black List') or Jurisdictions under "
                    "Increased Monitoring ('Grey List') as of the 2026-10-30 FATF Plenary; previously "
                    "exited FATF Jurisdictions under Increased Monitoring ('Grey List') on 2023-10-27."
                ),
                effective_as_of="2026-10-30",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-WEB-fatf-pa-2026`",
            ),
        ),
        evidence_rows=(
            EvidenceLedgerRow(
                evidence_id="EV-WEB-fatf-pa-2026",
                source_and_tier="FATF-MER-FUR · T1",
                doc_date="2026-10-30",
                location_anchor="L1-L5",
                verbatim_span="Not listed on FATF High-Risk Jurisdictions ('Black List') or Grey List.",
                gate_verdicts="A:T1 · B:VERBATIM · C:STRICT · D:ENTAILED",
            ),
        ),
        rejection_rows=(
            RejectionAuditRow(
                slot_id="fatf_monitoring_status",
                evidence_id="EV-WEB-stale-2021",
                failure_code=ValidationFailureCode.STALE_PUBLICATION_DATE,
                detail="Doc date 2021-06-01 precedes cutoff 2023-01-01",
            ),
        ),
        provenance_edges=(
            ProvenanceEdge(
                slot_id="fatf_monitoring_status",
                from_evidence_id="EV-VOUCHER-EGMONT-ROSTER:PA",
                relation=ProvenanceRelation.VOUCHES_AUTHORITY,
                to_evidence_id="EV-WEB-fatf-pa-2026",
                detail="Egmont vouches UAF Panama",
            ),
        ),
        inference_nodes=(
            InferenceNode(
                inference_id="INF-fiu_and_aml_supervision:fatf_monitoring_status",
                slot_id="fatf_monitoring_status",
                input_evidence_ids=("EV-WEB-fatf-pa-2026", "EV-WEB-fincen-pa-exit"),
                derived_verdict=SlotVerdict.RESOLVED,
                derived_claim="Not listed on FATF Grey/Black List as of 2026-10-30.",
                rationale="Multi-source corroboration across independent authorities",
            ),
        ),
    )
    sec2 = ResolvedSectionDeliverable(
        jurisdiction_label="Panama (PA)",
        section_spec=prio_spec,
        matrix_rows=(
            SectionMatrixRow(
                slot_id="ti_cpi_score",
                required_subject="Transparency International CPI Score",
                validated_fact_claim="Corruption Perceptions Index score: 33.00 / 100 (2025 vintage, HIGHER_IS_LOWER_RISK).",
                effective_as_of="2025",
                tier_and_lens="T2 · NGO_CIVIL_SOCIETY",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-IDX-cpi-pa-2025` *(supersedes `EV-IDX-cpi-pa-2024`)*",
            ),
        ),
        evidence_rows=(
            EvidenceLedgerRow(
                evidence_id="EV-IDX-cpi-pa-2025",
                source_and_tier="TI-CPI (`indices_vault.db`) · T2",
                doc_date="2025",
                location_anchor="CPI2025!D92",
                verbatim_span="Panama | CPI Score: 33.00",
                gate_verdicts="A:T2 · B:CELL_ANCHOR · C:ACTIVE · D:ZERO_LLM_TRUTH",
            ),
        ),
        rejection_rows=(),
        provenance_edges=(
            ProvenanceEdge(
                slot_id="ti_cpi_score",
                from_evidence_id="EV-IDX-cpi-pa-2025",
                relation=ProvenanceRelation.SUPERSEDES,
                to_evidence_id="EV-IDX-cpi-pa-2024",
                detail="TI-CPI 2025 vintage supersedes prior vintage score",
            ),
        ),
    )

    dossier = compile_country_dossier((sec1, sec2), min_pub_date="2023-01-01")
    audit_db = tmp_path / "audit_spine.db"
    bundle_json = tmp_path / "pa_bundle.json"

    with AuditSpineStore(audit_db) as store:
        run_rec = store.record_dossier_run(dossier, llm_mode=LlmExecutionMode.OFFLINE)
        exported = store.export_run_bundle(
            run_rec.run_id,
            output_path=bundle_json,
            specs_by_id={ctrl_spec.section_id: ctrl_spec, prio_spec.section_id: prio_spec},
        )
        assert exported.verify_integrity() is True

    reloaded = load_audit_bundle_json(bundle_json, verify_digest=True)
    assert reloaded.schema_version == AUDIT_BUNDLE_SCHEMA_VERSION
    assert reloaded.verify_integrity() is True
    assert reloaded.run_record.run_id == run_rec.run_id
    assert reloaded.run_record.deliverable_sha256 == run_rec.deliverable_sha256
    assert len(reloaded.rollup_rows) == 2
    assert len(reloaded.atomic_claims) == 2
    assert len(reloaded.master_evidence_rows) == 2
    assert len(reloaded.master_rejection_rows) == 1
    assert len(reloaded.master_provenance_edges) == 2
    assert len(reloaded.master_inference_nodes) == 1

    raw_dict = json.loads(bundle_json.read_text(encoding="utf-8"))
    cpi_entry = next(c for c in raw_dict["atomic_claims"] if c["slot_id"] == "ti_cpi_score")
    assert cpi_entry["cited_evidence_ids"] == ["EV-IDX-cpi-pa-2025"]
    assert cpi_entry["superseded_evidence_ids"] == ["EV-IDX-cpi-pa-2024"]

    # Tampering with a single fact claim must fail cryptographic payload verification
    raw_dict["atomic_claims"][0]["validated_fact_claim"] = "Tampered claim text."
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_text(json.dumps(raw_dict), encoding="utf-8")
    with pytest.raises(ValueError, match="payload_sha256 mismatch"):
        load_audit_bundle_json(tampered_path, verify_digest=True)


def test_dossier_diff_fatf_ratings_monitoring_indices_sanctions_and_supersession(
    tmp_path: Path,
) -> None:
    ctrl_spec, prio_spec = _sample_specs()
    specs_map = {ctrl_spec.section_id: ctrl_spec, prio_spec.section_id: prio_spec}

    # Baseline Run A (2023 posture: on Grey List, R.24 PC, IO.5 ME, CPI 35, WGI -0.45, GITOC 6.70, no OFAC, OECD gap)
    sec1_a = ResolvedSectionDeliverable(
        jurisdiction_label="Panama (PA)",
        section_spec=ctrl_spec,
        matrix_rows=(
            SectionMatrixRow(
                slot_id="fatf_monitoring_status",
                required_subject="FATF Plenary Grey/Black-List posture",
                validated_fact_claim=(
                    "Listed on FATF Jurisdictions under Increased Monitoring ('Grey List') as of the "
                    "2023-06-23 FATF Plenary, working with FATF/FSRBs to address strategic AML/CFT/CPF deficiencies."
                ),
                effective_as_of="2023-06-23",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-WEB-fatf-pa-2023`",
            ),
            SectionMatrixRow(
                slot_id="r24_transparency_rating",
                required_subject="FATF R.24 Technical Compliance Rating",
                validated_fact_claim="Rated PC on R.24 under 2013 Methodology (GAFILAT, MER 2018-01-15).",
                effective_as_of="2018-01-15",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-FATF-pa-mer-r24`",
            ),
            SectionMatrixRow(
                slot_id="io5_effectiveness_rating",
                required_subject="FATF IO.5 Effectiveness Rating",
                validated_fact_claim="Rated ME on IO.5 under 2013 Methodology (GAFILAT, MER 2018-01-15).",
                effective_as_of="2018-01-15",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-FATF-pa-mer-io5`",
            ),
            SectionMatrixRow(
                slot_id="fiu_statutory_mandate",
                required_subject="National FIU statutory mandate",
                validated_fact_claim="Law 23 of 2015 establishes UAF Panama as the national FIU.",
                effective_as_of="2015-04-27",
                tier_and_lens="T1 · DOMESTIC",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-WEB-uaf-law23`",
            ),
        ),
        evidence_rows=(
            EvidenceLedgerRow("EV-WEB-fatf-pa-2023", "FATF-MER-FUR · T1", "2023-06-23", "L1-L4", "Grey List", "A:T1"),
            EvidenceLedgerRow("EV-FATF-pa-mer-r24", "GAFILAT MER · T1", "2018-01-15", "p. 110", "Rated PC", "A:T1"),
            EvidenceLedgerRow("EV-FATF-pa-mer-io5", "GAFILAT MER · T1", "2018-01-15", "p. 88", "Rated ME", "A:T1"),
            EvidenceLedgerRow("EV-WEB-uaf-law23", "UAF Panama · T1", "2015-04-27", "L10-L14", "Law 23", "A:T1"),
        ),
        rejection_rows=(),
    )
    sec2_a = ResolvedSectionDeliverable(
        jurisdiction_label="Panama (PA)",
        section_spec=prio_spec,
        matrix_rows=(
            SectionMatrixRow(
                slot_id="ti_cpi_score",
                required_subject="Transparency International CPI Score",
                validated_fact_claim="Corruption Perceptions Index score: 35.00 / 100 (2023 vintage, HIGHER_IS_LOWER_RISK).",
                effective_as_of="2023",
                tier_and_lens="T2 · NGO_CIVIL_SOCIETY",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-IDX-cpi-pa-2023`",
            ),
            SectionMatrixRow(
                slot_id="wb_wgi_control_of_corruption",
                required_subject="World Bank WGI Control of Corruption",
                validated_fact_claim="Control of Corruption Estimate score: -0.45 / 2.5 (2023 vintage, HIGHER_IS_LOWER_RISK).",
                effective_as_of="2023",
                tier_and_lens="T2 · GLOBAL",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-IDX-wgi-pa-2023`",
            ),
            SectionMatrixRow(
                slot_id="gitoc_state_embedded_actors",
                required_subject="GI-TOC State-Embedded Criminal Actors",
                validated_fact_claim="State-embedded actors score: 6.50 / 10 (2023 vintage, HIGHER_IS_HIGHER_RISK).",
                effective_as_of="2023",
                tier_and_lens="T2 · NGO_CIVIL_SOCIETY",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-IDX-oci-pa-2023`",
            ),
            SectionMatrixRow(
                slot_id="us_ofac_corruption_sanctions",
                required_subject="US OFAC Global Magnitsky / Corruption Sanctions",
                validated_fact_claim="No active OFAC corruption designations identified.",
                effective_as_of="2023-06-01",
                tier_and_lens="T1 · US_CENTRIC",
                verdict=SlotVerdict.PROVEN_ABSENCE,
                evidence_ids_display="`EV-WEB-ofac-pa-2023`",
            ),
            SectionMatrixRow(
                slot_id="oecd_bribery_enforcement",
                required_subject="OECD Anti-Bribery Enforcement Posture",
                validated_fact_claim="No candidate claim passed all 4 validation gates across vetted leads.",
                effective_as_of="N/A",
                tier_and_lens="T1+ REQUIRED",
                verdict=SlotVerdict.UNPUBLISHED_GAP,
                evidence_ids_display="—",
            ),
        ),
        evidence_rows=(
            EvidenceLedgerRow("EV-IDX-cpi-pa-2023", "TI-CPI · T2", "2023", "D92", "35.00", "A:T2"),
            EvidenceLedgerRow("EV-IDX-wgi-pa-2023", "WB-WGI · T2", "2023", "REST", "-0.45", "A:T2"),
            EvidenceLedgerRow("EV-IDX-oci-pa-2023", "GITOC-OCI · T2", "2023", "T135", "6.50", "A:T2"),
            EvidenceLedgerRow("EV-WEB-ofac-pa-2023", "US-OFAC · T1", "2023-06-01", "L1-L3", "0 designations", "A:T1"),
        ),
        rejection_rows=(),
    )

    # Target Run B (2026 posture: exited Grey List, R.24 upgraded PC->LC superseding MER chunk,
    # IO.5 downgraded ME->LE, FIU statute unchanged, CPI worsened 35->33, WGI improved -0.45->-0.20,
    # GITOC worsened 6.50->7.00, OFAC added, OECD gap resolved -> CONTESTED)
    sec1_b = ResolvedSectionDeliverable(
        jurisdiction_label="Panama (PA)",
        section_spec=ctrl_spec,
        matrix_rows=(
            SectionMatrixRow(
                slot_id="fatf_monitoring_status",
                required_subject="FATF Plenary Grey/Black-List posture",
                validated_fact_claim=(
                    "Not listed on FATF High-Risk Jurisdictions ('Black List') or Jurisdictions under "
                    "Increased Monitoring ('Grey List') as of the 2026-10-30 FATF Plenary; previously "
                    "exited FATF Jurisdictions under Increased Monitoring ('Grey List') on 2023-10-27."
                ),
                effective_as_of="2026-10-30",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-WEB-fatf-pa-2026`",
            ),
            SectionMatrixRow(
                slot_id="r24_transparency_rating",
                required_subject="FATF R.24 Technical Compliance Rating",
                validated_fact_claim="Rated LC on R.24 under 2013 Methodology (GAFILAT, FUR 2024-07-10).",
                effective_as_of="2024-07-10",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-FATF-pa-fur-r24` *(supersedes `EV-FATF-pa-mer-r24`)*",
            ),
            SectionMatrixRow(
                slot_id="io5_effectiveness_rating",
                required_subject="FATF IO.5 Effectiveness Rating",
                validated_fact_claim="Rated LE on IO.5 under 2022 Methodology (GAFILAT, MER 2026-03-01).",
                effective_as_of="2026-03-01",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-FATF-pa-mer26-io5`",
            ),
            SectionMatrixRow(
                slot_id="fiu_statutory_mandate",
                required_subject="National FIU statutory mandate",
                validated_fact_claim="Law 23 of 2015 establishes UAF Panama as the national FIU.",
                effective_as_of="2015-04-27",
                tier_and_lens="T1 · DOMESTIC",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-WEB-uaf-law23`",
            ),
        ),
        evidence_rows=(
            EvidenceLedgerRow("EV-WEB-fatf-pa-2026", "FATF-MER-FUR · T1", "2026-10-30", "L1-L4", "Not listed", "A:T1"),
            EvidenceLedgerRow("EV-FATF-pa-fur-r24", "GAFILAT FUR · T1", "2024-07-10", "p. 14", "Rated LC", "A:T1"),
            EvidenceLedgerRow("EV-FATF-pa-mer26-io5", "GAFILAT MER · T1", "2026-03-01", "p. 92", "Rated LE", "A:T1"),
            EvidenceLedgerRow("EV-WEB-uaf-law23", "UAF Panama · T1", "2015-04-27", "L10-L14", "Law 23", "A:T1"),
        ),
        rejection_rows=(),
        provenance_edges=(
            ProvenanceEdge(
                slot_id="r24_transparency_rating",
                from_evidence_id="EV-FATF-pa-fur-r24",
                relation=ProvenanceRelation.SUPERSEDES,
                to_evidence_id="EV-FATF-pa-mer-r24",
                detail="FUR 2024 supersedes MER 2018",
            ),
        ),
    )
    sec2_b = ResolvedSectionDeliverable(
        jurisdiction_label="Panama (PA)",
        section_spec=prio_spec,
        matrix_rows=(
            SectionMatrixRow(
                slot_id="ti_cpi_score",
                required_subject="Transparency International CPI Score",
                validated_fact_claim="Corruption Perceptions Index score: 33.00 / 100 (2025 vintage, HIGHER_IS_LOWER_RISK).",
                effective_as_of="2025",
                tier_and_lens="T2 · NGO_CIVIL_SOCIETY",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-IDX-cpi-pa-2025` *(supersedes `EV-IDX-cpi-pa-2023`)*",
            ),
            SectionMatrixRow(
                slot_id="wb_wgi_control_of_corruption",
                required_subject="World Bank WGI Control of Corruption",
                validated_fact_claim="Control of Corruption Estimate score: -0.20 / 2.5 (2025 vintage, HIGHER_IS_LOWER_RISK).",
                effective_as_of="2025",
                tier_and_lens="T2 · GLOBAL",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-IDX-wgi-pa-2025` *(supersedes `EV-IDX-wgi-pa-2023`)*",
            ),
            SectionMatrixRow(
                slot_id="gitoc_state_embedded_actors",
                required_subject="GI-TOC State-Embedded Criminal Actors",
                validated_fact_claim="State-embedded actors score: 7.00 / 10 (2025 vintage, HIGHER_IS_HIGHER_RISK).",
                effective_as_of="2025",
                tier_and_lens="T2 · NGO_CIVIL_SOCIETY",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-IDX-oci-pa-2025` *(supersedes `EV-IDX-oci-pa-2023`)*",
            ),
            SectionMatrixRow(
                slot_id="us_ofac_corruption_sanctions",
                required_subject="US OFAC Global Magnitsky / Corruption Sanctions",
                validated_fact_claim="OFAC Global Magnitsky maintains 4 active designations linked to Panama.",
                effective_as_of="2026-08-01",
                tier_and_lens="T1 · US_CENTRIC",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display="`EV-WEB-ofac-pa-2026`",
            ),
            SectionMatrixRow(
                slot_id="oecd_bribery_enforcement",
                required_subject="OECD Anti-Bribery Enforcement Posture",
                validated_fact_claim="[EV-WEB-oecd-1] Active investigations | VS | [EV-WEB-dom-1] Investigations suspended.",
                effective_as_of="2026-05-01",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.CONTESTED,
                evidence_ids_display="`EV-WEB-oecd-1`, `EV-WEB-dom-1`",
            ),
        ),
        evidence_rows=(
            EvidenceLedgerRow("EV-IDX-cpi-pa-2025", "TI-CPI · T2", "2025", "D92", "33.00", "A:T2"),
            EvidenceLedgerRow("EV-IDX-wgi-pa-2025", "WB-WGI · T2", "2025", "REST", "-0.20", "A:T2"),
            EvidenceLedgerRow("EV-IDX-oci-pa-2025", "GITOC-OCI · T2", "2025", "T135", "7.00", "A:T2"),
            EvidenceLedgerRow("EV-WEB-ofac-pa-2026", "US-OFAC · T1", "2026-08-01", "L1-L5", "4 designations", "A:T1"),
            EvidenceLedgerRow("EV-WEB-oecd-1", "OECD-WGB · T1", "2026-05-01", "p. 10", "Active", "A:T1"),
            EvidenceLedgerRow("EV-WEB-dom-1", "Domestic · T1", "2026-05-01", "p. 2", "Suspended", "A:T1"),
        ),
        rejection_rows=(),
    )

    dossier_a = compile_country_dossier((sec1_a, sec2_a), min_pub_date="2022-01-01")
    dossier_b = compile_country_dossier((sec1_b, sec2_b), min_pub_date="2024-01-01")

    audit_db = tmp_path / "spine.db"
    with AuditSpineStore(audit_db) as store:
        rec_a = store.record_dossier_run(dossier_a)
        rec_b = store.record_dossier_run(dossier_b)
        diff_from_spine = diff_latest_jurisdiction_runs(store, "PA", specs_by_id=specs_map)
        bundle_a = store.export_run_bundle(rec_a.run_id, specs_by_id=specs_map)
        bundle_b = store.export_run_bundle(rec_b.run_id, specs_by_id=specs_map)

    diff_from_bundles = diff_audit_bundles(bundle_a, bundle_b)
    assert diff_from_spine.to_dict() == diff_from_bundles.to_dict()
    assert diff_from_spine.base_run.run_id == rec_a.run_id
    assert diff_from_spine.target_run.run_id == rec_b.run_id
    assert diff_from_spine.total_compared_slots == 9
    assert diff_from_spine.unchanged_slot_count == 1  # fiu_statutory_mandate

    by_slot = {d.slot_id: d for d in diff_from_spine.slot_deltas}
    assert by_slot["fatf_monitoring_status"].change_kind == SlotChangeKind.FATF_MONITORING_EXITED
    assert by_slot["fatf_monitoring_status"].risk_direction == RiskDirection.RISK_DECREASED

    assert by_slot["r24_transparency_rating"].change_kind == SlotChangeKind.FATF_RATING_UPGRADE
    assert by_slot["r24_transparency_rating"].risk_direction == RiskDirection.RISK_DECREASED
    assert by_slot["r24_transparency_rating"].superseded_evidence_ids == ("EV-FATF-pa-mer-r24",)

    assert by_slot["io5_effectiveness_rating"].change_kind == SlotChangeKind.FATF_RATING_DOWNGRADE
    assert by_slot["io5_effectiveness_rating"].risk_direction == RiskDirection.RISK_INCREASED

    assert by_slot["ti_cpi_score"].change_kind == SlotChangeKind.INDEX_SCORE_WORSENED
    assert by_slot["ti_cpi_score"].risk_direction == RiskDirection.RISK_INCREASED

    assert by_slot["wb_wgi_control_of_corruption"].change_kind == SlotChangeKind.INDEX_SCORE_IMPROVED
    assert by_slot["wb_wgi_control_of_corruption"].risk_direction == RiskDirection.RISK_DECREASED

    assert by_slot["gitoc_state_embedded_actors"].change_kind == SlotChangeKind.INDEX_SCORE_WORSENED
    assert by_slot["gitoc_state_embedded_actors"].risk_direction == RiskDirection.RISK_INCREASED

    assert by_slot["us_ofac_corruption_sanctions"].change_kind == SlotChangeKind.SANCTIONS_OR_ADVISORY_ADDED
    assert by_slot["us_ofac_corruption_sanctions"].risk_direction == RiskDirection.RISK_INCREASED

    assert by_slot["oecd_bribery_enforcement"].change_kind == SlotChangeKind.NEW_CONTRADICTION
    assert by_slot["oecd_bribery_enforcement"].risk_direction == RiskDirection.RISK_INCREASED

    ev_status = {e.evidence_id: (e.delta_status, e.replaced_by_evidence_id) for e in diff_from_spine.evidence_deltas}
    assert ev_status["EV-FATF-pa-mer-r24"] == ("SUPERSEDED", "EV-FATF-pa-fur-r24")
    assert ev_status["EV-IDX-cpi-pa-2023"] == ("SUPERSEDED", "EV-IDX-cpi-pa-2025")
    assert ev_status["EV-WEB-ofac-pa-2026"] == ("ADDED", None)

    md = diff_from_spine.to_markdown()
    assert "## Table Δ0: Executive Section Drift Summary" in md
    assert "## Table ΔA: Material Slot & Risk Delta Matrix" in md
    assert "## Table ΔB: Added, Superseded & Removed Evidence Anchors" in md


def test_cli_out_json_and_diff_country_dossiers_end_to_end(tmp_path: Path) -> None:
    audit_db = tmp_path / "cli_audit.db"
    bundle_pa_path = tmp_path / "pa_section_bundle.json"
    bundle_ir_path = tmp_path / "ir_section_bundle.json"
    exported_path = tmp_path / "exported_from_spine.json"
    diff_md_path = tmp_path / "diff_report.md"
    diff_json_path = tmp_path / "diff_report.json"

    # Run 1: PA single section with --audit-db and --out-json (100% clean-room seeders only)
    cmd_run_pa = [
        sys.executable,
        str(REPO_ROOT / "scripts" / "run_section_research.py"),
        "PA",
        "fiu_and_aml_supervision",
        "2023-01-01",
        "--ledger-db",
        ":memory:",
        "--fatf-db",
        "",
        "--indices-db",
        "",
        "--live-db",
        "",
        "--incsr-db",
        "",
        "--audit-db",
        str(audit_db),
        "--out-json",
        str(bundle_pa_path),
    ]
    res_pa = subprocess.run(cmd_run_pa, capture_output=True, text=True, check=True)
    assert "Table A: Section Resolution Matrix" in res_pa.stdout
    loaded_pa = load_audit_bundle_json(bundle_pa_path, verify_digest=True)
    assert loaded_pa.verify_integrity() is True
    assert loaded_pa.run_record.jurisdiction_label.endswith("(PA)")

    # Run 2: IR single section (HIGH_RISK_CALL_FOR_ACTION on Slot S2.01) to produce a real diff
    cmd_run_ir = [
        sys.executable,
        str(REPO_ROOT / "scripts" / "run_section_research.py"),
        "IR",
        "fiu_and_aml_supervision",
        "2023-01-01",
        "--ledger-db",
        ":memory:",
        "--fatf-db",
        "",
        "--indices-db",
        "",
        "--live-db",
        "",
        "--incsr-db",
        "",
        "--audit-db",
        str(audit_db),
        "--out-json",
        str(bundle_ir_path),
    ]
    subprocess.run(cmd_run_ir, capture_output=True, text=True, check=True)

    # Verify --list-runs and --export-run
    res_list = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "diff_country_dossiers.py"),
            "--audit-db",
            str(audit_db),
            "--list-runs",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert loaded_pa.run_record.run_id in res_list.stdout

    subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "diff_country_dossiers.py"),
            "--audit-db",
            str(audit_db),
            "--export-run",
            loaded_pa.run_record.run_id,
            "--out-json",
            str(exported_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    reexported = load_audit_bundle_json(exported_path, verify_digest=True)
    assert reexported.run_record.run_id == loaded_pa.run_record.run_id

    # Diff the two verified JSON Audit Bundles via CLI
    res_diff = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "diff_country_dossiers.py"),
            "--base-json",
            str(bundle_pa_path),
            "--target-json",
            str(bundle_ir_path),
            "--out",
            str(diff_md_path),
            "--out-json",
            str(diff_json_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "FATF_MONITORING_ESCALATED" in res_diff.stdout
    diff_payload = json.loads(diff_json_path.read_text(encoding="utf-8"))
    assert diff_payload["schema_version"] == "fincrime_dossier_diff.v1"
    assert any(
        d["change_kind"] == "FATF_MONITORING_ESCALATED" and d["risk_direction"] == "RISK_INCREASED"
        for d in diff_payload["slot_deltas"]
    )
