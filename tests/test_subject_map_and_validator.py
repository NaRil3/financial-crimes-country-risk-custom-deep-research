"""Comprehensive unit tests for Milestone M5: Subject Map DAG, 4-Gate Validator, K=3 retries & Markdown deliverable."""

from __future__ import annotations

from pathlib import Path

import pytest

from fincrime_research.ingestion import CrawlbergKreuzbergExtractor, LiveEvidenceStore, slice_snapshot_deterministically
from fincrime_research.ledger import AuthorityLedgerStore, seed_egmont_fiu_snapshot, seed_v03_ledger
from fincrime_research.models import AuthorityTier, SlotClass, SlotVerdict, TemporalMode
from fincrime_research.orchestrator import EvidenceWindow, SectionResearchOrchestrator
from fincrime_research.specs import MustNotCoverFence, ResolutionMechanism, SubjectSlotSpec, load_subject_map_yaml
from fincrime_research.validation import (
    CandidateClaim,
    FourGateValidator,
    SectionDeliverableCompiler,
    ValidationFailureCode,
)
from fincrime_research.vault import PreflightTruthResolver

REPO_ROOT = Path(__file__).resolve().parents[1]
SPECS_DIR = REPO_ROOT / "config" / "specs"
SEEDERS_DIR = REPO_ROOT / "data" / "seeders"


@pytest.fixture()
def seeded_ledger() -> AuthorityLedgerStore:
    store = AuthorityLedgerStore(":memory:")
    seed_v03_ledger(store)
    seed_egmont_fiu_snapshot(store, SEEDERS_DIR / "egmont_fiu_roster.json")
    yield store
    store.close()


def _sample_slot(
    temporal_mode: TemporalMode = TemporalMode.STRICT_RECENCY,
    min_tier: AuthorityTier = AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
    slot_class: SlotClass = SlotClass.SUPERVISORY_EFFECTIVENESS,
) -> SubjectSlotSpec:
    return SubjectSlotSpec(
        slot_id="s_test",
        description="Test supervisory slot",
        required=True,
        slot_class=slot_class,
        minimum_tier=min_tier,
        temporal_mode=temporal_mode,
        resolution=ResolutionMechanism.VALIDATED_CLAIM,
    )


def test_subject_map_yaml_loader_and_cycle_detection():
    spec = load_subject_map_yaml(SPECS_DIR / "beneficial_ownership_and_transparency.yaml")
    assert spec.section_id == "beneficial_ownership_and_transparency"
    ordered_ids = [s.slot_id for s in spec.topological_slots()]
    assert ordered_ids.index("r24_principal_deficiencies") < ordered_ids.index("bo_public_access_tier")

    # Verify cycle detection raises ValueError
    cyclic_yaml = """
section_id: bad_cycle
title: Cyclic Map
must_cover:
  - id: slot_a
    description: A
    depends_on: slot_b
  - id: slot_b
    description: B
    depends_on: slot_a
"""
    with pytest.raises(ValueError, match="Circular dependency"):
        load_subject_map_yaml(cyclic_yaml)


def test_four_gate_validator_catches_every_adversarial_failure_mode(
    seeded_ledger: AuthorityLedgerStore,
):
    validator = FourGateValidator(ledger_store=seeded_ledger)
    slot = _sample_slot()
    raw_doc = (
        "In FY2025, FIAU Malta imposed 18 administrative penalties totaling EUR 1,450,000 "
        "on corporate service providers. Central UBO register is not accessible to the general public."
    )

    # 1. Valid domestic Tier-1 FIU claim passes all 4 gates
    valid = CandidateClaim(
        slot_id="s_test",
        fact_claim="FIAU Malta imposed 18 administrative penalties totaling EUR 1,450,000 in 2025.",
        verbatim_span="FIAU Malta imposed 18 administrative penalties totaling EUR 1,450,000",
        raw_source_body=raw_doc,
        evidence_id="EV-WEB-001",
        source_label="FIAU Malta",
        location_anchor="L12-14",
        doc_date="2025-11-01",
        effective_as_of="2025-11",
        source_url="https://fiaumalta.org/reports/2025.pdf",
    )
    res_ok = validator.validate(slot, valid, jurisdiction_iso="MT", min_pub_date="2024-01-01")
    assert res_ok.passed
    assert res_ok.gate_badges == ("A:T1", "B:VERBATIM", "C:ACTIVE", "D:ENTAILS")

    # 2. Gate A: must_not_cover scope fence violation (e.g., citing R.25 trusts in an R.24 section)
    fence = MustNotCoverFence("trusts", "r25_section", (r"\bRecommendation 25\b",))
    fenced_cand = CandidateClaim(**{**valid.__dict__, "fact_claim": "Under Recommendation 25, FIAU Malta imposed 18 penalties totaling EUR 1,450,000 in 2025."})
    res_fence = validator.validate(slot, fenced_cand, "MT", must_not_cover=(fence,))
    assert not res_fence.passed
    assert res_fence.failure_code == ValidationFailureCode.MUST_NOT_COVER_VIOLATION

    # 3. Gate A: Unranked SEO blog rejected
    blog_cand = CandidateClaim(**{**valid.__dict__, "source_url": "https://aml-seo-blog.io/malta"})
    res_blog = validator.validate(slot, blog_cand, "MT")
    assert not res_blog.passed
    assert res_blog.failure_code == ValidationFailureCode.TIER_VIOLATION

    # 4. Gate B: Paraphrased / fabricated quote rejected
    bad_quote = CandidateClaim(**{**valid.__dict__, "verbatim_span": "FIAU levied eighteen fines worth 1.45M"})
    res_quote = validator.validate(slot, bad_quote, "MT")
    assert not res_quote.passed
    assert res_quote.failure_code == ValidationFailureCode.VERBATIM_MISMATCH

    # 5. Gate B (C-03): Numeric token hallucination (claim inflates 18 -> 28 penalties!)
    bad_num = CandidateClaim(
        **{
            **valid.__dict__,
            "fact_claim": "FIAU Malta imposed 28 administrative penalties totaling EUR 1,450,000 in 2025.",
        }
    )
    res_num = validator.validate(slot, bad_num, "MT")
    assert not res_num.passed
    assert res_num.failure_code == ValidationFailureCode.NUMERIC_UNGROUNDED

    # 6. Gate C: Stale document on STRICT_RECENCY vs allowed on IN_FORCE_VERIFIED when post_cutoff_verified
    stale_cand = CandidateClaim(**{**valid.__dict__, "doc_date": "2021-06-01", "fact_claim": "FIAU Malta imposed 18 administrative penalties totaling EUR 1,450,000."})
    res_stale = validator.validate(slot, stale_cand, "MT", min_pub_date="2024-01-01")
    assert not res_stale.passed
    assert res_stale.failure_code == ValidationFailureCode.STALE_PUBLICATION_DATE

    in_force_slot = _sample_slot(temporal_mode=TemporalMode.IN_FORCE_VERIFIED)
    verified_old = CandidateClaim(**{**stale_cand.__dict__, "post_cutoff_verified": True})
    assert validator.validate(in_force_slot, verified_old, "MT", min_pub_date="2024-01-01").passed

    # 7. Gate D: Draft bill masquerading as enacted rule rejected (`DRAFT_NOT_ENACTED`)
    draft_doc = "A draft bill before Parliament proposes requiring UBO audits within 30 days."
    draft_cand = CandidateClaim(
        **{
            **valid.__dict__,
            "raw_source_body": draft_doc,
            "verbatim_span": draft_doc,
            "fact_claim": "Statutory law requires UBO audits within 30 days in 2025.",
        }
    )
    res_draft = validator.validate(slot, draft_cand, "MT")
    assert not res_draft.passed
    assert res_draft.failure_code == ValidationFailureCode.DRAFT_NOT_ENACTED

    # 8. Gate D: PROVEN_ABSENCE succeeds only when span explicitly states absence
    unproven_abs = CandidateClaim(
        **{
            **valid.__dict__,
            "fact_claim": "FIAU Malta imposed 18 administrative penalties totaling EUR 1,450,000 in 2025.",
            "claim_polarity": "PROVEN_ABSENCE",
        }
    )
    assert validator.validate(slot, unproven_abs, "MT").failure_code == ValidationFailureCode.UNPROVEN_ABSENCE

    proven_abs = CandidateClaim(
        **{
            **valid.__dict__,
            "fact_claim": "Central UBO register is not accessible to the general public.",
            "verbatim_span": "Central UBO register is not accessible to the general public.",
            "claim_polarity": "PROVEN_ABSENCE",
        }
    )
    assert validator.validate(slot, proven_abs, "MT").passed


def test_orchestrator_k_retry_recovery_and_interlocked_markdown_output(
    seeded_ledger: AuthorityLedgerStore,
):
    """
    Verify that when Attempt 1 fails a validation gate (e.g. stale publication date or numeric
    hallucination), the orchestrator retries on Window 2, logs Attempt 1 in Table C, and resolves
    Table A + Table B cleanly.
    """
    spec_yaml = """
section_id: mini_bo_test
title: Mini Beneficial Ownership Verification
must_cover:
  - id: domestic_bo_supervision_posture
    description: Domestic FIU beneficial-ownership supervision posture
    slot_class: supervisory_effectiveness
    minimum_tier: T1
    temporal_mode: STRICT_RECENCY
    resolution: validated_claim
    trigger_patterns:
      - "beneficial ownership"
      - "administrative penalties"
"""
    spec = load_subject_map_yaml(spec_yaml)
    extractor = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)

    with LiveEvidenceStore(":memory:") as live_store:
        # Slice 1 (stale 2021 bulletin -> will fail Gate C STRICT_RECENCY against min_pub_date='2024-01-01')
        snap_old = extractor.snapshot_from_markdown(
            "## BO Supervision\n\nIn 2021, FIAU issued 5 administrative penalties for beneficial ownership breaches.",
            source_url="https://fiaumalta.org/2021-report",
            source_id="FIU-MT",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso="MT",
            pub_date="2021-05-01",
        )
        live_store.save_snapshot_and_slices(
            snap_old,
            slice_snapshot_deterministically(snap_old, ["beneficial ownership"], slot_hint="domestic_bo_supervision_posture"),
        )

        # Slice 2 (fresh 2026 bulletin -> passes all 4 gates on retry attempt 2!)
        snap_new = extractor.snapshot_from_markdown(
            "## BO Supervision\n\nIn 2025, FIAU imposed 18 administrative penalties for beneficial ownership breaches.",
            source_url="https://fiaumalta.org/2026-report",
            source_id="FIU-MT",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso="MT",
            pub_date="2026-02-01",
        )
        live_store.save_snapshot_and_slices(
            snap_new,
            slice_snapshot_deterministically(snap_new, ["beneficial ownership"], slot_hint="domestic_bo_supervision_posture"),
        )

        resolver = PreflightTruthResolver(ledger_store=seeded_ledger)
        validator = FourGateValidator(ledger_store=seeded_ledger)
        orch = SectionResearchOrchestrator(
            preflight_resolver=resolver,
            validator=validator,
            live_store=live_store,
            max_retries_per_slot=3,
        )
        deliverable = orch.run_section("MT", spec=spec, min_pub_date="2024-01-01")

        assert len(deliverable.matrix_rows) == 1
        assert deliverable.matrix_rows[0].verdict == SlotVerdict.RESOLVED
        assert "18 administrative penalties" in deliverable.matrix_rows[0].validated_fact_claim

        # Stale Attempt 1 must be recorded transparently in Table C Rejection Audit Log
        assert len(deliverable.rejection_rows) == 1
        assert deliverable.rejection_rows[0].failure_code == ValidationFailureCode.STALE_PUBLICATION_DATE

        md = deliverable.to_markdown()
        assert "## Table A: Section Resolution Matrix" in md
        assert "## Table B: Evidence Audit Ledger" in md
        assert "## Table C: Rejected / Superseded Candidate Audit Log" in md
        assert "EV-WEB-FIU-MT_" in md
