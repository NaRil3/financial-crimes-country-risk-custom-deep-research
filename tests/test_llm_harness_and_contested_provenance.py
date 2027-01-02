"""
Deterministic unit tests for Milestone M11 (`UD-001`, `UD-006`, `UD-024`, `LD-019`):
  1. Automatic `PROVEN_ABSENCE` polarity detection in `DeterministicVerbatimClaimExtractor`
  2. Multi-source corroboration (`ProvenanceRelation.SUPPORTS` -> `RESOLVED` with multiple Evidence IDs)
     vs. genuine cross-authority contradiction (`ProvenanceRelation.CONTRADICTS` -> `CONTESTED`)
     and `Table D: Provenance & Contradiction Graph` rendering
  3. Local 14B–32B OpenAI-compatible grammar-constrained LLM harness (`build_llm_components` for
     `extract-and-judge` and `judge-only`, JSON-schema `strict=True`, `K=3` feedback loop, and telemetry).
"""

from __future__ import annotations

import io
import json
from unittest.mock import patch

from fincrime_research.ingestion import (
    CrawlbergKreuzbergExtractor,
    LiveEvidenceStore,
    ingest_eu_sanctions_regimes_bytes,
    ingest_un_consolidated_xml_bytes,
    slice_us_nexus_snapshot,
)
from fincrime_research.ledger import AuthorityLedgerStore, seed_v03_ledger
from fincrime_research.models import (
    AuthorityTier,
    CountryAuthorityRecord,
    CountryAuthorityRole,
    LlmExecutionMode,
    ProvenanceRelation,
    SlotVerdict,
)
from fincrime_research.orchestrator import (
    LocalOpenAIGrammarExtractor,
    SectionResearchOrchestrator,
    build_llm_components,
)
from fincrime_research.specs import load_subject_map_yaml, load_taxonomy_specs
from fincrime_research.validation import FourGateValidator, LocalOpenAIGrammarJudge
from fincrime_research.vault import PreflightTruthResolver


class _FakeHttpResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


def test_deterministic_proven_absence_verdict():
    spec = load_subject_map_yaml(
        """
section_id: bo_absence_check
title: Beneficial Ownership Registry Check
must_cover:
  - id: central_ubo_register_status
    description: Central beneficial ownership registry establishment and public access status
    slot_class: statutory
    minimum_tier: T1
    temporal_mode: STRICT_RECENCY
    resolution: validated_claim
    trigger_patterns:
      - "beneficial ownership"
      - "central"
"""
    )
    ext = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)
    with AuthorityLedgerStore(":memory:") as ledger, LiveEvidenceStore(":memory:") as live:
        seed_v03_ledger(ledger)
        ledger.upsert_country_authorities(
            [
                CountryAuthorityRecord(
                    authority_id="FIU-XX",
                    jurisdiction_iso="PA",
                    role=CountryAuthorityRole.NATIONAL_FIU,
                    agency_name="UAF Panama",
                    domain="uaf.gob.pa",
                    homepage_url="https://www.uaf.gob.pa/",
                )
            ]
        )
        snap = ext.snapshot_from_markdown(
            "## Registry Access\n\nPanama's central beneficial ownership register is not accessible to the general public under Law 129.",
            source_url="https://www.uaf.gob.pa/bo-notice",
            source_id="FIU-XX",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso="PA",
            pub_date="2026-03-01",
        )
        live.save_snapshot_and_slices(snap, slice_us_nexus_snapshot(snap))

        orch = SectionResearchOrchestrator(
            preflight_resolver=PreflightTruthResolver(ledger_store=ledger),
            validator=FourGateValidator(ledger_store=ledger),
            live_store=live,
        )
        deliv = orch.run_section("PA", spec, min_pub_date="2025-01-01")
        row = deliv.matrix_rows[0]
        assert row.verdict == SlotVerdict.PROVEN_ABSENCE
        assert "not accessible to the general public" in row.validated_fact_claim


def test_multisource_corroboration_supports_vs_contested_contradiction():
    # 1. Corroboration (`supports`): UN-SANCTIONS + EU-SANCTIONS both affirmatively report Iran PF regimes
    un_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<CONSOLIDATED_LIST dateGenerated="2026-12-01T00:00:00.000Z">
  <INDIVIDUALS/>
  <ENTITIES>
    <ENTITY>
      <FIRST_NAME>IRN NUCLEAR PROCUREMENT CO</FIRST_NAME>
      <UN_LIST_TYPE>Iran</UN_LIST_TYPE>
      <REFERENCE_NUMBER>IRNe.001</REFERENCE_NUMBER>
      <COMMENTS1>Designated for nuclear proliferation procurement activities.</COMMENTS1>
    </ENTITY>
  </ENTITIES>
</CONSOLIDATED_LIST>"""
    eu_json = json.dumps(
        {
            "data": [
                {
                    "id": "IRN-1",
                    "specification": "Restrictive measures against Iran nuclear proliferation",
                    "notes": "EU restrictive measures targeting Iran nuclear proliferation and ballistic missile programs.",
                    "amendment": 1760000000,
                    "country": {"data": {"code": "IR"}},
                    "measures": {"data": [{"description": "Asset freeze"}]},
                    "legal_acts": {"data": []},
                }
            ]
        }
    ).encode("utf-8")

    with AuthorityLedgerStore(":memory:") as ledger, LiveEvidenceStore(":memory:") as live:
        seed_v03_ledger(ledger)
        ingest_un_consolidated_xml_bytes(live, un_xml)
        ingest_eu_sanctions_regimes_bytes(live, eu_json)

        orch = SectionResearchOrchestrator(
            preflight_resolver=PreflightTruthResolver(ledger_store=ledger),
            validator=FourGateValidator(ledger_store=ledger),
            live_store=live,
            max_corroborating_sources=2,
        )
        pf_spec = next(s for s in load_taxonomy_specs() if s.section_id == "fincen_proliferation_financing")
        pf_deliv = orch.run_section("IR", pf_spec, min_pub_date="2025-01-01")
        pf_row = next(
            r for r in pf_deliv.matrix_rows if r.slot_id == "multilateral_allied_pf_sanctions_designations"
        )
        # Corroborating affirmative claims resolve to RESOLVED (not CONTESTED) with 2 Evidence IDs + SUPPORTS edge
        assert pf_row.verdict == SlotVerdict.RESOLVED
        assert "EV-WEB-UN-SANCTIONS" in pf_row.evidence_ids_display
        assert "EV-WEB-EU-SANCTIONS" in pf_row.evidence_ids_display
        support_edges = [
            e for e in pf_deliv.provenance_edges if e.relation == ProvenanceRelation.SUPPORTS
        ]
        assert len(support_edges) == 1
        assert "## Table D: Provenance & Contradiction Graph" in pf_deliv.to_markdown()

    # 2. Contradiction (`contradicts` -> `CONTESTED`): Domestic FIU claims public access while WB-STAR states not publicly accessible
    conflict_spec = load_subject_map_yaml(
        """
section_id: bo_conflict_check
title: Beneficial Ownership Conflict Check
must_cover:
  - id: bo_access_posture
    description: Beneficial ownership register public access posture
    slot_class: statutory
    minimum_tier: T2
    temporal_mode: STRICT_RECENCY
    resolution: validated_claim
    trigger_patterns:
      - "beneficial ownership"
"""
    )
    ext = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)
    with AuthorityLedgerStore(":memory:") as ledger, LiveEvidenceStore(":memory:") as live:
        seed_v03_ledger(ledger)
        ledger.upsert_country_authorities(
            [
                CountryAuthorityRecord(
                    authority_id="FIU-PA",
                    jurisdiction_iso="PA",
                    role=CountryAuthorityRole.NATIONAL_FIU,
                    agency_name="UAF Panama",
                    domain="uaf.gob.pa",
                    homepage_url="https://www.uaf.gob.pa/",
                )
            ]
        )
        snap_aff = ext.snapshot_from_markdown(
            "## Registry Reform\n\nPanama's beneficial ownership register is publicly accessible and fully operational nationwide.",
            source_url="https://www.uaf.gob.pa/press-release",
            source_id="FIU-PA",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso="PA",
            pub_date="2026-02-01",
        )
        snap_neg = ext.snapshot_from_markdown(
            "## StAR Review\n\nIn practice, Panama's beneficial ownership register is not publicly accessible to civil society or journalists.",
            source_url="https://star.worldbank.org/panama-bo-review",
            source_id="WB-STAR",
            authority_tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
            jurisdiction_iso="PA",
            pub_date="2026-04-01",
        )
        live.save_snapshot_and_slices(snap_aff, slice_us_nexus_snapshot(snap_aff))
        live.save_snapshot_and_slices(snap_neg, slice_us_nexus_snapshot(snap_neg))

        orch = SectionResearchOrchestrator(
            preflight_resolver=PreflightTruthResolver(ledger_store=ledger),
            validator=FourGateValidator(ledger_store=ledger),
            live_store=live,
            max_corroborating_sources=2,
        )
        c_deliv = orch.run_section("PA", conflict_spec, min_pub_date="2025-01-01")
        c_row = c_deliv.matrix_rows[0]
        assert c_row.verdict == SlotVerdict.CONTESTED
        assert " | VS | " in c_row.validated_fact_claim
        contra_edges = [
            e for e in c_deliv.provenance_edges if e.relation == ProvenanceRelation.CONTRADICTS
        ]
        assert len(contra_edges) == 1


def test_local_14b_32b_grammar_llm_harness_retry_and_telemetry():
    spec = load_subject_map_yaml(
        """
section_id: llm_harness_check
title: Local Small-LLM Grammar Harness Test
must_cover:
  - id: fiu_penalty_stats
    description: FIU administrative penalty count and total fine value
    slot_class: supervisory_effectiveness
    minimum_tier: T1
    temporal_mode: STRICT_RECENCY
    resolution: validated_claim
    trigger_patterns:
      - "penalties"
"""
    )
    ext = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)
    captured_requests: list[dict] = []
    extract_attempt = 0

    def fake_safe_urlopen(req, timeout=30, **kwargs):
        nonlocal extract_attempt
        body = json.loads(req.data.decode("utf-8"))
        captured_requests.append(body)
        schema_name = body["response_format"]["json_schema"]["name"]

        if schema_name == "slot_claim_extraction":
            extract_attempt += 1
            if extract_attempt == 1:
                # Simulate Attempt 1 hallucinating '99' penalties -> must fail Gate B C-03 numeric check
                resp_content = json.dumps(
                    {
                        "has_answer": True,
                        "fact_claim": "FIAU Malta imposed 99 administrative penalties in 2025.",
                        "verbatim_span": "In 2025, FIAU Malta imposed 18 administrative penalties totaling EUR 1,450,000.",
                        "claim_polarity": "AFFIRMATIVE",
                    }
                )
            else:
                # Attempt 2 receives NUMERIC_UNGROUNDED feedback and emits exact grounded number '18'
                resp_content = json.dumps(
                    {
                        "has_answer": True,
                        "fact_claim": "FIAU Malta imposed 18 administrative penalties totaling EUR 1,450,000 in 2025.",
                        "verbatim_span": "In 2025, FIAU Malta imposed 18 administrative penalties totaling EUR 1,450,000.",
                        "claim_polarity": "AFFIRMATIVE",
                    }
                )
        else:
            assert schema_name == "gate_d_legal_entailment"
            resp_content = json.dumps(
                {
                    "enacted_or_disclosed": True,
                    "entity_scope_matches": True,
                    "absence_proven_if_negative": True,
                    "short_reason": "Grounded enacted supervisory penalty statistics.",
                }
            )

        envelope = {"choices": [{"message": {"content": resp_content}}]}
        return _FakeHttpResponse(json.dumps(envelope).encode("utf-8"))

    with (
        AuthorityLedgerStore(":memory:") as ledger,
        LiveEvidenceStore(":memory:") as live,
        patch("fincrime_research.orchestrator.safe_urlopen", side_effect=fake_safe_urlopen),
        patch("fincrime_research.validation.gates.safe_urlopen", side_effect=fake_safe_urlopen),
    ):
        seed_v03_ledger(ledger)
        ledger.upsert_country_authorities(
            [
                CountryAuthorityRecord(
                    authority_id="FIU-MT",
                    jurisdiction_iso="MT",
                    role=CountryAuthorityRole.NATIONAL_FIU,
                    agency_name="FIAU Malta",
                    domain="fiaumalta.org",
                    homepage_url="https://fiaumalta.org/",
                )
            ]
        )
        # Provide 2 windows from FIU-MT so retry Attempt 2 corrects Attempt 1's C-03 numeric rejection
        for idx, tag in ((1, "sec1"), (2, "sec2")):
            snap = ext.snapshot_from_markdown(
                f"## Enforcement {idx}\n\nIn 2025, FIAU Malta imposed 18 administrative penalties totaling EUR 1,450,000.",
                source_url=f"https://fiaumalta.org/report-{tag}",
                source_id="FIU-MT",
                authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                jurisdiction_iso="MT",
                pub_date="2026-01-15",
            )
            live.save_snapshot_and_slices(snap, slice_us_nexus_snapshot(snap))

        llm_extractor, llm_validator = build_llm_components(
            LlmExecutionMode.EXTRACT_AND_JUDGE,
            ledger_store=ledger,
            base_url="http://127.0.0.1:8080/v1",
            model="qwen2.5-14b-instruct",
        )
        assert isinstance(llm_extractor, LocalOpenAIGrammarExtractor)
        assert isinstance(llm_validator.gate_d_judge, LocalOpenAIGrammarJudge)

        orch = SectionResearchOrchestrator(
            preflight_resolver=PreflightTruthResolver(ledger_store=ledger),
            validator=llm_validator,
            extractor=llm_extractor,
            live_store=live,
        )
        deliv = orch.run_section("MT", spec, min_pub_date="2025-01-01")
        assert deliv.matrix_rows[0].verdict == SlotVerdict.RESOLVED
        assert "18 administrative penalties" in deliv.matrix_rows[0].validated_fact_claim
        assert "D:LLM_ENTAILS" in deliv.evidence_rows[0].gate_verdicts
        # Attempt 1 numeric hallucination ('99') was caught by Gate B and logged in Table C
        assert len(deliv.rejection_rows) == 1
        assert deliv.rejection_rows[0].failure_code.value == "NUMERIC_UNGROUNDED"
        # Attempt 2 prompt included NUMERIC_UNGROUNDED feedback and strict json_schema grammar
        assert all(r["response_format"]["json_schema"]["strict"] is True for r in captured_requests)
        second_extract_prompt = captured_requests[1]["messages"][1]["content"]
        assert "NUMERIC_UNGROUNDED" in second_extract_prompt
        assert llm_extractor.call_count == 2
        assert llm_validator.gate_d_judge.call_count == 1
