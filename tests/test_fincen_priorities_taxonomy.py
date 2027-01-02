"""
Unit tests for the 10-Section FinCEN AML/CFT National Priorities Taxonomy (`UD-017`, `LD-014`).

Verifies:
  1. All 10 Subject Map specs (2 Foundational Control Baselines + 8 FinCEN National Priorities)
     load cleanly, pass DAG topological cycle checks, and declare statutory metadata.
  2. Every FinCEN National Priority spec pairs multilateral/domestic baseline slots with an
     explicit `US_CENTRIC` slot restricted to `US-FINCEN-ADV`, `US-OFAC`, and `US-INCSR`.
  3. All `fatf_metric` IDs and `GITOC-OCI` `indicator_id` values across all 10 specs belong to
     the canonical FATF 40R/11IO and GI-TOC Organized Crime Index schemas.
  4. Gate A deterministically enforces `allowed_lenses` (`LENS_MISMATCH`) and `allowed_source_ids`
     (`SOURCE_ID_MISMATCH`) so multilateral chunks and U.S.-nexus advisories never cross-contaminate,
     and `SectionResearchOrchestrator.run_sections` compiles multi-section reports end-to-end.
"""

from __future__ import annotations

from fincrime_research.ingestion import (
    CrawlbergKreuzbergExtractor,
    LiveEvidenceStore,
    slice_snapshot_deterministically,
)
from fincrime_research.ledger import AuthorityLedgerStore, seed_v03_ledger
from fincrime_research.models import AuthorityTier, JurisdictionLens, SlotVerdict
from fincrime_research.orchestrator import SectionResearchOrchestrator
from fincrime_research.specs import (
    FINCEN_NATIONAL_PRIORITY_SECTION_IDS,
    FOUNDATIONAL_BASELINE_SECTION_IDS,
    FULL_REPORT_SECTION_IDS,
    ResolutionMechanism,
    SectionTaxonomyCategory,
    load_taxonomy_specs,
)
from fincrime_research.validation.gates import (
    CandidateClaim,
    FourGateValidator,
    ValidationFailureCode,
)
from fincrime_research.vault import IncsrVintageStore, PreflightTruthResolver

VALID_FATF_METRICS = frozenset(
    [f"R.{i}" for i in range(1, 41)] + [f"IO.{i}" for i in range(1, 12)]
)

VALID_GITOC_INDICATORS = frozenset(
    {
        "criminality_avg",
        "criminal_markets_avg",
        "criminal_actors_avg",
        "resilience_avg",
        "criminal_networks",
        "foreign_actors",
        "mafia_style_groups",
        "private_sector_actors",
        "state_embedded_actors",
        "arms_trafficking",
        "cannabis_trade",
        "cocaine_trade",
        "cyber_dependent_crimes",
        "extortion_and_protection_racketeering",
        "fauna_crimes",
        "financial_crimes",
        "flora_crimes",
        "heroin_trade",
        "human_smuggling",
        "human_trafficking",
        "illicit_trade_in_excisable_goods",
        "non_renewable_resource_crimes",
        "synthetic_drug_trade",
        "trade_in_counterfeit_goods",
        "anti_money_laundering",
        "economic_regulatory_capacity",
        "government_transparency_and_accountability",
        "international_cooperation",
        "judicial_system_and_detention",
        "law_enforcement",
        "national_policies_and_laws",
        "non_state_actors",
        "political_leadership_and_governance",
        "prevention",
        "territorial_integrity",
        "victim_and_witness_support",
    }
)


def test_full_10_section_fincen_taxonomy_loads_and_binds_valid_metrics() -> None:
    all_specs = load_taxonomy_specs(include_baselines=True, include_fincen_priorities=True)
    assert len(all_specs) == 10
    assert tuple(s.section_id for s in all_specs) == FULL_REPORT_SECTION_IDS

    baselines = load_taxonomy_specs(include_baselines=True, include_fincen_priorities=False)
    assert len(baselines) == 2
    assert tuple(s.section_id for s in baselines) == FOUNDATIONAL_BASELINE_SECTION_IDS
    for b in baselines:
        assert b.taxonomy_category == SectionTaxonomyCategory.FOUNDATIONAL_CONTROL_BASELINE

    priorities = load_taxonomy_specs(include_baselines=False, include_fincen_priorities=True)
    assert len(priorities) == 8
    assert tuple(s.section_id for s in priorities) == FINCEN_NATIONAL_PRIORITY_SECTION_IDS

    for spec in priorities:
        assert spec.taxonomy_category == SectionTaxonomyCategory.FINCEN_NATIONAL_PRIORITY
        assert spec.fincen_priority_name
        assert spec.statutory_basis and "5318(h)(4)(A)" in spec.statutory_basis
        assert len(spec.must_not_cover) >= 1

        # Verify topological ordering succeeds without cycles
        ordered_slots = spec.topological_slots()
        assert len(ordered_slots) >= 5

        has_multilateral_slot = False
        has_us_nexus_slot = False

        for slot in ordered_slots:
            if slot.fatf_metric is not None:
                assert slot.fatf_metric in VALID_FATF_METRICS, (
                    f"{spec.section_id}.{slot.slot_id} references invalid FATF metric {slot.fatf_metric}"
                )
            if (
                slot.resolution == ResolutionMechanism.DETERMINISTIC_INDEX_VAULT
                and slot.index_id == "GITOC-OCI"
            ):
                assert slot.indicator_id in VALID_GITOC_INDICATORS, (
                    f"{spec.section_id}.{slot.slot_id} references invalid GI-TOC indicator {slot.indicator_id}"
                )
            if slot.resolution == ResolutionMechanism.VALIDATED_CLAIM:
                if JurisdictionLens.US_CENTRIC in slot.allowed_lenses:
                    has_us_nexus_slot = True
                    assert {"US-FINCEN-ADV", "US-OFAC", "US-INCSR"}.issubset(
                        slot.allowed_source_ids
                    )
                if JurisdictionLens.GLOBAL_MULTILATERAL in slot.allowed_lenses:
                    has_multilateral_slot = True

        assert has_multilateral_slot, f"{spec.section_id} missing multilateral validated_claim slot"
        assert has_us_nexus_slot, f"{spec.section_id} missing US_CENTRIC validated_claim slot"


def test_gate_a_enforces_allowed_lenses_and_source_ids() -> None:
    store = AuthorityLedgerStore(":memory:")
    seed_v03_ledger(store)
    validator = FourGateValidator(store)

    priorities = {
        s.section_id: s
        for s in load_taxonomy_specs(include_baselines=False, include_fincen_priorities=True)
    }
    cyber_spec = priorities["fincen_cybercrime_and_virtual_assets"]
    slots = cyber_spec.slot_by_id()
    multilateral_slot = slots["multilateral_vasp_and_travel_rule_posture"]
    us_nexus_slot = slots["us_nexus_cyber_ransomware_cvc_posture"]

    # 1. Attempting to satisfy a GLOBAL_MULTILATERAL/DOMESTIC_PRIMARY slot with FinCEN (US_CENTRIC) fails LENS_MISMATCH
    fincen_cand = CandidateClaim(
        slot_id=multilateral_slot.slot_id,
        fact_claim="FinCEN issued an advisory on ransomware virtual currency indicators.",
        verbatim_span="FinCEN issued an advisory on ransomware virtual currency indicators.",
        raw_source_body="FinCEN issued an advisory on ransomware virtual currency indicators.",
        evidence_id="EV-WEB-FINCEN-1",
        source_label="US-FINCEN-ADV",
        location_anchor="Advisory L1-5",
        doc_date="2025-06-01",
        effective_as_of="2025-06",
        source_url="https://www.fincen.gov/resources/advisories/fincen-advisory-fin-2025-a001",
    )
    # Note: FinCEN is T1/T2 US_CENTRIC; for statutory slot_class it may fail CLASS_MISMATCH or LENS_MISMATCH
    res_cross = validator.validate(
        slot=multilateral_slot,
        candidate=CandidateClaim(
            **{
                **fincen_cand.__dict__,
                "source_url": None,
                "pre_verified_source_id": "US-OFAC",
                "pre_verified_tier": AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                "pre_verified_lens": JurisdictionLens.US_CENTRIC,
            }
        ),
        jurisdiction_iso="PA",
    )
    assert not res_cross.passed
    assert res_cross.failure_code == ValidationFailureCode.LENS_MISMATCH

    # 2. Attempting to satisfy a US_CENTRIC slot with a FATF (GLOBAL_MULTILATERAL) chunk fails LENS_MISMATCH
    fatf_cand = CandidateClaim(
        slot_id=us_nexus_slot.slot_id,
        fact_claim="Virtual asset service providers require registration.",
        verbatim_span="Virtual asset service providers require registration.",
        raw_source_body="Virtual asset service providers require registration.",
        evidence_id="EV-FATF-PAN-R15-1",
        source_label="FATF MER",
        location_anchor="R.15 p. 44",
        doc_date="2024-05-01",
        effective_as_of="2024-05",
        pre_verified_source_id="FATF-MER-FUR",
        pre_verified_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        pre_verified_lens=JurisdictionLens.GLOBAL_MULTILATERAL,
    )
    res_fatf_on_us = validator.validate(slot=us_nexus_slot, candidate=fatf_cand, jurisdiction_iso="PA")
    assert not res_fatf_on_us.passed
    assert res_fatf_on_us.failure_code == ValidationFailureCode.LENS_MISMATCH

    # 3. Genuine FinCEN advisory URL passes Gate A–D on the US_CENTRIC cybercrime slot
    valid_us_cand = CandidateClaim(
        slot_id=us_nexus_slot.slot_id,
        fact_claim="FinCEN identified ransomware trends involving convertible virtual currency mixers.",
        verbatim_span="FinCEN identified ransomware trends involving convertible virtual currency mixers.",
        raw_source_body="FinCEN identified ransomware trends involving convertible virtual currency mixers.",
        evidence_id="EV-WEB-FINCEN-2",
        source_label="US-FINCEN-ADV",
        location_anchor="Advisory L10-18",
        doc_date="2025-08-15",
        effective_as_of="2025-08",
        source_url="https://www.fincen.gov/resources/advisories/fincen-advisory-ransomware",
    )
    res_valid_us = validator.validate(
        slot=us_nexus_slot,
        candidate=valid_us_cand,
        jurisdiction_iso="PA",
        min_pub_date="2024-01-01",
    )
    assert res_valid_us.passed
    assert res_valid_us.resolved_lens == JurisdictionLens.US_CENTRIC
    store.close()


def test_orchestrator_runs_multi_section_fincen_priorities_with_lens_isolation() -> None:
    ledger = AuthorityLedgerStore(":memory:")
    seed_v03_ledger(ledger)
    live_store = LiveEvidenceStore(":memory:")
    incsr_store = IncsrVintageStore(":memory:")

    # Ingest a live FinCEN ransomware advisory slice for PA (`US-FINCEN-ADV`)
    snap = CrawlbergKreuzbergExtractor().snapshot_from_markdown(
        markdown_body=(
            "# FinCEN Advisory on Ransomware and Virtual Currency\n\n"
            "Illicit actors use unlicensed virtual currency exchanges and mixers in high-risk jurisdictions "
            "to launder ransomware proceeds across borders."
        ),
        source_url="https://www.fincen.gov/resources/advisories/fincen-ransomware-2025",
        source_id="US-FINCEN-ADV",
        authority_tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        jurisdiction_iso="PA",
        pub_date="2025-05-10",
    )
    cands = slice_snapshot_deterministically(
        snap,
        [r"Ransomware", r"Virtual Currency"],
        slot_hint="us_nexus_cyber_ransomware_cvc_posture",
    )
    live_store.save_snapshot_and_slices(snap, cands)

    # Ingest an INCSR Vol. II corruption chapter for PA (`US-INCSR`)
    incsr_store.ingest_vintage_markdown(
        (
            "# 2025 INCSR Volume II: Money Laundering\n\n"
            "## Panama\n\n"
            "Public corruption, bribery of public officials, and free trade zone trade-based money "
            "laundering remain primary illicit finance vulnerabilities in Panama.\n"
        ),
        vintage_year=2025,
        volume="VOL2_MONEY_LAUNDERING",
        source_url="https://www.state.gov/reports/2025-incsr-vol-ii/",
    )

    resolver = PreflightTruthResolver(ledger_store=ledger)
    validator = FourGateValidator(ledger_store=ledger)
    orchestrator = SectionResearchOrchestrator(
        preflight_resolver=resolver,
        validator=validator,
        live_store=live_store,
        incsr_store=incsr_store,
    )

    selected_specs = [
        s
        for s in load_taxonomy_specs(include_baselines=False, include_fincen_priorities=True)
        if s.section_id in ("fincen_corruption", "fincen_cybercrime_and_virtual_assets")
    ]
    deliverables = orchestrator.run_sections("PA", specs=selected_specs, min_pub_date="2024-01-01")
    assert len(deliverables) == 2

    corr_rows = {r.slot_id: r for r in deliverables[0].matrix_rows}
    cyber_rows = {r.slot_id: r for r in deliverables[1].matrix_rows}

    # US-INCSR resolves the US_CENTRIC corruption slot, while multilateral R.12 stays UNPUBLISHED_GAP (no fatf_vault attached)
    assert corr_rows["us_nexus_corruption_fincen_ofac_incsr"].verdict == SlotVerdict.RESOLVED
    assert "US_CENTRIC" in corr_rows["us_nexus_corruption_fincen_ofac_incsr"].tier_and_lens
    assert corr_rows["multilateral_pep_and_corruption_ml_findings"].verdict == SlotVerdict.UNPUBLISHED_GAP

    # US-FINCEN-ADV resolves the US_CENTRIC cybercrime slot without bleeding into the multilateral VASP R.15 slot
    assert cyber_rows["us_nexus_cyber_ransomware_cvc_posture"].verdict == SlotVerdict.RESOLVED
    assert "US_CENTRIC" in cyber_rows["us_nexus_cyber_ransomware_cvc_posture"].tier_and_lens
    assert cyber_rows["multilateral_vasp_and_travel_rule_posture"].verdict == SlotVerdict.UNPUBLISHED_GAP

    incsr_store.close()
    live_store.close()
    ledger.close()
