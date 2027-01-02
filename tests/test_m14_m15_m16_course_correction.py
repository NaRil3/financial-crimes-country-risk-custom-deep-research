"""
Comprehensive portable unit tests for Milestones M14, M15, and M16 (`UD-028` 5-Point Drift Remediation):
  - M14 (Drifts #1 & #2):
    * `#catalog-profile` vs `#crossref-abstract` vs substantive full-report slice precedence, ensuring
      bibliographic summaries never short-circuit `OnDemandLeadFetcher` (`--fetch-live-leads`).
    * `fatf_rag.db` `chunks_fts` BM25 query compilation (`_build_fatf_fts5_query`), acronym word-boundary
      guards (`'STR'` must never match `'infrastructure'`), and flattened PDF rating/digit-grid filtering.
  - M15 (Drifts #3 & #4):
    * Official FATF High-Risk ('Black List') & Increased Monitoring ('Grey List' + exit dates + suspended
      membership) parser (`parse_govuk_fatf_lists_payload`, `parse_fincen_plenary_exit_dates`,
      `ingest_fatf_monitoring_snapshots`) resolving `fatf_monitoring_status` (`Slot S2.01`).
    * CC0 Wikidata `IOSCO-DIRECTORY` securities/VASP regulator harvester & seeder, `robots.txt`-compliant
      RSS 2.0 XML harvester (`GITOC-REP`), and SQLite `manual_inventory_queue.resolved` synchronization.
  - M16 (Drift #5):
    * Immutable SQLite `AuditSpineStore` (`audit_runs`, `audit_evidence_anchors`, `audit_atomic_claims`,
      `audit_rejection_log`, `audit_provenance_edges`, `audit_inference_nodes`) with `SHA-256` digests.
    * `vouches_authority` provenance edges on seeded domestic regulator claims and `InferenceNode` /
      `cites_upstream` edges on multi-source corroborated or `CONTESTED` resolutions.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from fincrime_research.ingestion import (
    CrawlbergKreuzbergExtractor,
    LiveEvidenceStore,
    OnDemandLeadFetcher,
    slice_snapshot_deterministically,
)
from fincrime_research.ledger import (
    AuthorityLedgerStore,
    FetchResult,
    ImfCountryReportRecord,
    build_fatf_monitoring_records,
    fetch_wikidata_iosco_securities_regulators,
    harvest_rss_feed_urls,
    ingest_fatf_monitoring_snapshots,
    ingest_imf_catalog_snapshots,
    ingest_imf_report_file,
    parse_fincen_plenary_exit_dates,
    parse_govuk_fatf_lists_payload,
    register_imf_catalog_in_store,
    save_iosco_securities_snapshot_json,
    seed_egmont_fiu_snapshot,
    seed_iosco_securities_snapshot,
    seed_v03_ledger,
)
from fincrime_research.models import (
    AuthorityTier,
    CountryAuthorityRole,
    EscalationRoute,
    LlmExecutionMode,
    ManualInventoryItem,
    NonReadableReason,
    ProvenanceRelation,
    SlotVerdict,
)
from fincrime_research.orchestrator import (
    DeterministicVerbatimClaimExtractor,
    EvidenceWindow,
    SectionResearchOrchestrator,
    _build_fatf_fts5_query,
    _compile_trigger_regex,
    _is_flattened_rating_table_noise,
)
from fincrime_research.specs import load_subject_map_yaml
from fincrime_research.validation import AuditSpineStore, FourGateValidator
from fincrime_research.vault import PreflightTruthResolver

REPO_ROOT = Path(__file__).resolve().parents[1]
SPECS_DIR = REPO_ROOT / "config" / "specs"
SEEDERS_DIR = REPO_ROOT / "data" / "seeders"


def test_m14_substantive_slice_precedence_and_non_blocking_live_fetch(tmp_path: Path) -> None:
    """
    Verify Drift #1 fix:
      1. Pre-seeded `#catalog-profile` and `#crossref-abstract` slices do NOT cause
         `has_snapshot_for_url(canonical_url)` to return True, nor do they block `OnDemandLeadFetcher`.
      2. Substantive full-report slices (`rank 2`) strictly beat `#crossref-abstract` (`rank 1`),
         which strictly beat `#catalog-profile` (`rank 0`).
    """
    rec = ImfCountryReportRecord(
        report_id="IMF-FSAP-BCP:PA:FSAP_AML_INTEGRITY:2024:9798400284762.002",
        source_id="IMF-FSAP-BCP",
        jurisdiction_iso2="PA",
        country_name="Panama",
        report_kind="FSAP_AML_INTEGRITY",
        report_number="2024/234",
        pub_date="2024-07-19",
        pub_year=2024,
        doi="10.5089/9798400284762.002",
        canonical_url="https://elibrary.imf.org/view/journals/002/2024/234/002.2024.issue-234-en.xml",
        title="Panama: Financial Sector Assessment Program - Technical Note on AML/CFT",
        abstract="Enhancing transparency of legal persons in Panama has been a top Financial Integrity priority.",
    )

    with AuthorityLedgerStore(":memory:") as ledger, LiveEvidenceStore(":memory:") as live_store:
        seed_v03_ledger(ledger)
        register_imf_catalog_in_store(ledger, [rec])
        ingest_imf_catalog_snapshots(live_store, [rec])

        # Canonical URL itself must NOT be marked fetched yet
        assert not live_store.has_snapshot_for_url(rec.canonical_url)

        fiu_spec = load_subject_map_yaml(SPECS_DIR / "fiu_and_aml_supervision.yaml")
        resolver = PreflightTruthResolver(ledger_store=ledger)
        validator = FourGateValidator(ledger_store=ledger)

        # Before full-report ingestion, #crossref-abstract (rank 1) beats #catalog-profile (rank 0)
        orch_1 = SectionResearchOrchestrator(
            preflight_resolver=resolver,
            validator=validator,
            live_store=live_store,
        )
        deliv_1 = orch_1.run_section("PA", spec=fiu_spec, min_pub_date="2024-01-01")
        rows_1 = {r.slot_id: r for r in deliv_1.matrix_rows}
        assert "Enhancing transparency of legal persons" in (
            rows_1["imf_fsap_bcp_supervisory_posture"].validated_fact_claim
        )

        # Verify --fetch-live-leads still triggers OnDemandLeadFetcher despite cached abstract/profile
        fetched_urls: list[str] = []
        ext = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)

        class _StubExtractor(CrawlbergKreuzbergExtractor):
            def fetch_and_snapshot(self, url, source_id, authority_tier, jurisdiction_iso=None, pub_date=None):
                fetched_urls.append(url)
                return ext.snapshot_from_markdown(
                    "## FSAP Full Report Findings\n\n"
                    "Full Financial Sector Assessment Program inspection confirmed 42 risk-based AML/CFT bank examinations.",
                    source_url=url,
                    source_id=source_id,
                    authority_tier=authority_tier,
                    jurisdiction_iso=jurisdiction_iso,
                    pub_date="2024-07-19",
                )

        lead_fetcher = OnDemandLeadFetcher(
            ledger_store=ledger,
            live_store=live_store,
            extractor=_StubExtractor(prefer_crawlberg=False),
            max_fetches_per_slot=1,
            max_fetches_per_run=2,
        )
        orch_2 = SectionResearchOrchestrator(
            preflight_resolver=resolver,
            validator=FourGateValidator(ledger_store=ledger),
            live_store=live_store,
            lead_fetcher=lead_fetcher,
        )
        deliv_2 = orch_2.run_section("PA", spec=fiu_spec, min_pub_date="2024-01-01")
        rows_2 = {r.slot_id: r for r in deliv_2.matrix_rows}

        assert rec.canonical_url in fetched_urls
        assert "42 risk-based AML/CFT bank examinations" in (
            rows_2["imf_fsap_bcp_supervisory_posture"].validated_fact_claim
        )


def test_m14_fts5_query_builder_word_boundaries_and_table_noise_filter() -> None:
    """Verify Drift #2 fix: FTS5 sanitization, acronym word boundaries, and flattened table rejection."""
    fts_q = _build_fatf_fts5_query(
        ("suspicious transaction", "STR", "Conclusions on IO.6", "Weighting and Conclusion")
    )
    assert fts_q == '"suspicious transaction" OR "STR"'

    # 'STR' must NEVER match 'infrastructure', while 'STR' as a token matches
    str_rx = _compile_trigger_regex("STR")
    assert not str_rx.search("major infrastructure investment and logistics")
    assert str_rx.search("FIU received 1,240 STR filings from banks.")

    # Flattened rating rows and unformatted numeric grids must be rejected in favor of prose
    assert _is_flattened_rating_table_noise(
        "Financial intelligence Low Moderate Moderate Moderate Low Low"
    )
    assert _is_flattened_rating_table_noise(
        "Year Reports STRs 2012 32 175 2013 7 25 2014 16 38 2015 7 30 2016 13 28"
    )
    assert not _is_flattened_rating_table_noise(
        "| Year | Reports | STRs | 2025 | 75 | 296 |"
    )

    fiu_spec = load_subject_map_yaml(SPECS_DIR / "fiu_and_aml_supervision.yaml")
    io6_slot = fiu_spec.slot_by_id()["io6_str_and_intelligence_findings"]
    win = EvidenceWindow(
        evidence_id="EV-FATF-TEST_IO6_001",
        source_label="FATF MER",
        location_anchor="IO.6 (p. 50-51)",
        doc_date="2024-05-01",
        effective_as_of="2024-05-01",
        raw_body=(
            "Financial intelligence Low Moderate Moderate Moderate Low Low\n"
            "Year Reports STRs 2019 12 140 2020 15 180 2021 19 210 2022 24 310\n"
            "The FIU disseminated 84 operational financial intelligence reports triggered by bank STR filings."
        ),
        pre_verified_source_id="FATF-MER-FUR",
        pre_verified_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
    )
    cand = DeterministicVerbatimClaimExtractor().extract(io6_slot, win)
    assert cand is not None
    assert "disseminated 84 operational financial intelligence reports" in cand.fact_claim


def test_m15_fatf_monitoring_status_iosco_seeder_rss_and_queue_sync(tmp_path: Path) -> None:
    """Verify Drifts #3 & #4 fixes: FATF Grey/Black list parser, IOSCO seeder, RSS harvester, and queue sync."""
    govuk_payload = {
        "public_updated_at": "2026-11-11T12:29:00+00:00",
        "details": {
            "body": (
                "<p>On 30 October 2026, the FATF published the most recent update to its lists.</p>"
                "<h3>Jurisdictions under Increased Monitoring</h3>"
                "<ul><li>Bolivia</li><li>British Virgin Islands</li><li>Kenya</li></ul>"
                "<h3>High-Risk Jurisdictions subject to a Call for Action</h3>"
                "<ul><li>Democratic People's Republic of Korea</li><li>Iran</li><li>Myanmar</li></ul>"
                "<p>Background Information</p>"
            )
        },
    }
    plenary_dt, grey_isos, black_isos, labels = parse_govuk_fatf_lists_payload(govuk_payload)
    assert plenary_dt == "2026-10-30"
    assert grey_isos == {"BO", "VG", "KE"}
    assert black_isos == {"KP", "IR", "MM"}

    fincen_html = (
        "<article>On October 30, 2026, the FATF removed Bulgaria, Cote d'Ivoire, "
        "Democratic Republic of the Congo, and Monaco from its list of Jurisdictions Under Increased Monitoring.</article>"
    )
    exits = parse_fincen_plenary_exit_dates([fincen_html])
    assert exits["MC"] == "2026-10-30"
    assert exits["CD"] == "2026-10-30"
    assert exits["PA"] == "2023-10-27"

    mon_recs = build_fatf_monitoring_records(
        plenary_date=plenary_dt,
        grey_list_isos=grey_isos,
        black_list_isos=black_isos,
        exit_dates_by_iso=exits,
        labels_by_iso=labels,
    )
    by_iso = {r.jurisdiction_iso2: r for r in mon_recs}
    assert by_iso["IR"].monitoring_status == "HIGH_RISK_CALL_FOR_ACTION"
    assert "countermeasures" in by_iso["IR"].summary_claim
    assert by_iso["VG"].monitoring_status == "INCREASED_MONITORING"
    assert by_iso["RU"].monitoring_status == "MEMBERSHIP_SUSPENDED"
    assert by_iso["MC"].monitoring_status == "NOT_LISTED"
    assert "2026-10-30" in (by_iso["MC"].last_grey_list_exit_date or "")

    # Mock Wikidata API for IOSCO harvester + RSS feed for GITOC-REP
    def fake_fetcher(url: str) -> FetchResult:
        if "list=search" in url:
            body = json.dumps({"query": {"search": [{"title": "Q953944"}]}})
        elif "ids=Q953944" in url:
            body = json.dumps(
                {
                    "entities": {
                        "Q953944": {
                            "labels": {"en": {"value": "U.S. Securities and Exchange Commission"}},
                            "claims": {
                                "P856": [{"mainsnak": {"datavalue": {"value": "https://www.sec.gov"}}}],
                                "P17": [{"mainsnak": {"datavalue": {"value": {"id": "Q30"}}}}],
                            },
                        }
                    }
                }
            )
        elif "ids=Q30" in url:
            body = json.dumps({"entities": {"Q30": {"labels": {"en": {"value": "United States"}}}}})
        elif url.endswith("/robots.txt"):
            body = "User-agent: *\nDisallow:\n"
        elif "paged=1" in url or url.endswith("/feed/"):
            body = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                "<rss version=\"2.0\"><channel><item>"
                "<title>Illicit Gold Trafficking in Peru and Colombia</title>"
                "<link>https://globalinitiative.net/analysis/illicit-gold-peru/</link>"
                "<pubDate>Wed, 14 Oct 2026 10:00:00 +0000</pubDate>"
                "</item></channel></rss>"
            )
        else:
            body = '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel></channel></rss>'
        return FetchResult(requested_url=url, final_url=url, status=200, body=body.encode("utf-8"))

    regs = fetch_wikidata_iosco_securities_regulators(fetcher=fake_fetcher)
    assert len(regs) == 1
    assert regs[0]["iso2"] == "US"
    assert regs[0]["url"] == "https://www.sec.gov"

    iosco_file = tmp_path / "iosco.json"
    save_iosco_securities_snapshot_json(regs, iosco_file)

    rss_entries = harvest_rss_feed_urls(
        source_id="GITOC-REP",
        feed_base_url="https://globalinitiative.net/feed/",
        max_pages=2,
        fetcher=fake_fetcher,
    )
    assert len(rss_entries) == 1
    assert set(rss_entries[0].jurisdictions) == {"PE", "CO"}

    with AuthorityLedgerStore(":memory:") as ledger, LiveEvidenceStore(":memory:") as live_store:
        seed_v03_ledger(ledger)
        s_sum = seed_iosco_securities_snapshot(ledger, iosco_file)
        assert s_sum.seeded_count == 1
        us_regs = ledger.query_country_authorities("US", role=CountryAuthorityRole.SECURITIES_VASP_REGULATOR)
        assert len(us_regs) == 1
        assert us_regs[0].vouched_by_source_id == "IOSCO-DIRECTORY"

        # Verify SQLite manual_inventory_queue.resolved update
        ledger.log_manual_inventory_item(
            ManualInventoryItem(
                source_id="GITOC-REP",
                domain="globalinitiative.net",
                target_url="https://globalinitiative.net/sitemap_index.xml",
                reason_code=NonReadableReason.NO_MACHINE_SITEMAP,
                escalation_route=EscalationRoute.CHROMIUM_OR_HUMAN,
                detail="404",
                logged_at="2027-01-01T00:00:00Z",
            )
        )
        assert len(ledger.list_manual_inventory_queue(unresolved_only=True)) == 1
        updated = ledger.mark_inventory_items_resolved("GITOC-REP", domain="globalinitiative.net")
        assert updated == 1
        assert len(ledger.list_manual_inventory_queue(unresolved_only=True)) == 0

        # Verify Slot S2.01 (fatf_monitoring_status) resolves end-to-end
        ingest_fatf_monitoring_snapshots(live_store, [by_iso["IR"], by_iso["MC"]])
        fiu_spec = load_subject_map_yaml(SPECS_DIR / "fiu_and_aml_supervision.yaml")
        orch = SectionResearchOrchestrator(
            preflight_resolver=PreflightTruthResolver(ledger_store=ledger),
            validator=FourGateValidator(ledger_store=ledger),
            live_store=live_store,
        )
        ir_deliv = orch.run_section("IR", spec=fiu_spec, min_pub_date="2026-01-01")
        ir_s201 = {r.slot_id: r for r in ir_deliv.matrix_rows}["fatf_monitoring_status"]
        assert ir_s201.verdict == SlotVerdict.RESOLVED
        assert "High-Risk Jurisdictions Subject to a Call for Action" in ir_s201.validated_fact_claim


def test_m16_audit_spine_sqlite_persistence_vouches_authority_and_inference_nodes(
    tmp_path: Path,
) -> None:
    """
    Verify Drift #5 fix:
      1. Domestic regulator claims vouched in `country_authorities` emit `vouches_authority` edges.
      2. Multi-source slot resolutions emit an explicit `InferenceNode` and `cites_upstream` edges.
      3. `AuditSpineStore` immutably persists `audit_runs` (with exact deliverable SHA-256),
         `audit_evidence_anchors`, `audit_atomic_claims`, `audit_rejection_log`,
         `audit_provenance_edges`, and `audit_inference_nodes`.
    """
    spec_yaml = """
section_id: audit_spine_test
title: Audit Spine Verification Section
must_cover:
  - id: domestic_and_multilateral_bo_slot
    description: Beneficial ownership registry access posture across domestic FIU and multilateral review
    slot_class: statutory
    minimum_tier: T1
    temporal_mode: STRICT_RECENCY
    resolution: validated_claim
    trigger_patterns:
      - "UBO register"
"""
    spec = load_subject_map_yaml(spec_yaml)
    ext = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)
    audit_db = tmp_path / "audit_spine.db"

    with (
        AuthorityLedgerStore(":memory:") as ledger,
        LiveEvidenceStore(":memory:") as live_store,
        AuditSpineStore(audit_db) as audit_store,
    ):
        seed_v03_ledger(ledger)
        seed_egmont_fiu_snapshot(ledger, SEEDERS_DIR / "egmont_fiu_roster.json")

        # 1. Stale attempt (will be logged to audit_rejection_log)
        snap_stale = ext.snapshot_from_markdown(
            "## UBO Access\n\nIn 2020, the UBO register was under construction.",
            source_url="https://fiaumalta.org/2020-ubo",
            source_id="FIU-MT",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso="MT",
            pub_date="2020-04-01",
        )
        live_store.save_snapshot_and_slices(
            snap_stale,
            slice_snapshot_deterministically(snap_stale, ["UBO register"], slot_hint="domestic_and_multilateral_bo_slot"),
        )

        # 2. Fresh Domestic Tier-1 FIU claim (vouched by EGMONT-ROSTER -> triggers vouches_authority!)
        snap_fiu = ext.snapshot_from_markdown(
            "## UBO Access\n\nMalta's central UBO register is restricted to competent authorities and subject persons.",
            source_url="https://fiaumalta.org/2026-ubo",
            source_id="FIU-MT",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso="MT",
            pub_date="2026-03-01",
        )
        live_store.save_snapshot_and_slices(
            snap_fiu,
            slice_snapshot_deterministically(snap_fiu, ["UBO register"], slot_hint="domestic_and_multilateral_bo_slot"),
        )

        # 3. Conflicting Multilateral Tier-1 IMF claim (triggers CONTESTED + InferenceNode + cites_upstream!)
        snap_imf = ext.snapshot_from_markdown(
            "## UBO Access\n\nMalta's central UBO register is publicly accessible and open to the general public.",
            source_url="https://elibrary.imf.org/view/journals/002/2026/010/002.2026.issue-010-en.xml",
            source_id="IMF-A4",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso="MT",
            pub_date="2026-04-01",
        )
        live_store.save_snapshot_and_slices(
            snap_imf,
            slice_snapshot_deterministically(snap_imf, ["UBO register"], slot_hint="domestic_and_multilateral_bo_slot"),
        )

        orch = SectionResearchOrchestrator(
            preflight_resolver=PreflightTruthResolver(ledger_store=ledger),
            validator=FourGateValidator(ledger_store=ledger),
            live_store=live_store,
            max_corroborating_sources=2,
        )
        dossier = orch.run_country_dossier("MT", specs=(spec,), min_pub_date="2025-01-01")
        md = dossier.to_markdown()
        run_rec = audit_store.record_dossier_run(
            dossier,
            llm_mode=LlmExecutionMode.OFFLINE,
            markdown_override=md,
        )

        assert run_rec.deliverable_sha256 == hashlib.sha256(md.encode("utf-8")).hexdigest()
        assert audit_store.get_run(run_rec.run_id) == run_rec

        claims = audit_store.get_atomic_claims(run_rec.run_id)
        assert len(claims) == 1
        assert claims[0].verdict == SlotVerdict.CONTESTED
        assert claims[0].claim_class == "derived_inference"

        edges = audit_store.get_provenance_edges(run_rec.run_id)
        relations = {e.relation for e in edges}
        assert ProvenanceRelation.VOUCHES_AUTHORITY in relations
        assert ProvenanceRelation.CONTRADICTS in relations
        assert ProvenanceRelation.CITES_UPSTREAM in relations

        vouch_edge = next(e for e in edges if e.relation == ProvenanceRelation.VOUCHES_AUTHORITY)
        assert "EGMONT-ROSTER" in vouch_edge.from_evidence_id

        inf_nodes = audit_store.get_inference_nodes(run_rec.run_id)
        assert len(inf_nodes) == 1
        assert inf_nodes[0].derived_verdict == SlotVerdict.CONTESTED
        assert len(inf_nodes[0].input_evidence_ids) == 2

        rejs = audit_store.get_rejections(run_rec.run_id)
        assert len(rejs) == 1
        assert rejs[0].failure_code.value == "STALE_PUBLICATION_DATE"
