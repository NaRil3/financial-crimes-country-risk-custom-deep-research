"""
Deterministic unit tests for Milestone M10 (`UD-024`, `LD-018`):
  - `OnDemandLeadFetcher` cache-first bounded fetching (`max_fetches_per_slot`, `max_fetches_per_run`)
  - Whole-snapshot FSM slicing so a country report fetched once serves multiple sections with 0 re-fetches
  - `UD-012` single-pass escalation logging + negative caching on `HTTP 403` / `robots.txt` / empty SPA shells
  - Seeded domestic `country_authorities` (Egmont FIU homepage -> same-domain outbound NRA/Annual Report PDF follow)
  - `dossier.metrics_requiring_web_delta` high-water-mark year filtering.
"""

from __future__ import annotations

from pathlib import Path

from fincrime_research.ingestion import (
    CrawlbergKreuzbergExtractor,
    LiveEvidenceStore,
    OnDemandLeadFetcher,
)
from fincrime_research.ledger import AuthorityLedgerStore, FetchResult, seed_v03_ledger
from fincrime_research.models import (
    AuthorityTier,
    CatalogUrlEntry,
    CountryAuthorityRecord,
    CountryAuthorityRole,
    EscalationRoute,
    NonReadableReason,
    SlotVerdict,
)
from fincrime_research.orchestrator import SectionResearchOrchestrator
from fincrime_research.specs import load_subject_map_yaml, resolve_section_spec_path
from fincrime_research.validation import FourGateValidator
from fincrime_research.vault import (
    CountryPreflightDossier,
    IndicesVaultStore,
    PreflightTruthResolver,
    RiskPolarity,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_ondemand_lead_fetcher_caches_whole_snapshot_across_sections():
    calls: list[str] = []
    gfi_url = "https://gfintegrity.org/mexico-wildlife-trafficking-and-corruption-flows/"
    html_payload = (
        "<html><body>"
        "<h1>Illicit Financial Flows in Mexico</h1>"
        "<h2>Wildlife Trafficking and Trade-Based Laundering</h2>"
        "<p>Transnational criminal networks in Mexico use trade-based money laundering and wildlife trafficking corridors.</p>"
        "<h2>Public Procurement Corruption and Asset Recovery</h2>"
        "<p>Public procurement bribery and corruption generate illicit proceeds requiring cross-border asset recovery in Mexico.</p>"
        "</body></html>"
    ).encode("utf-8")

    def fake_fetcher(url: str) -> FetchResult:
        calls.append(url)
        if url.endswith("/robots.txt"):
            return FetchResult(requested_url=url, final_url=url, status=200, body=b"User-agent: *\nAllow: /\n")
        if url == gfi_url:
            return FetchResult(requested_url=url, final_url=url, status=200, body=html_payload)
        return FetchResult(requested_url=url, final_url=url, status=404, body=b"", error="HTTP 404")

    with (
        AuthorityLedgerStore(":memory:") as ledger,
        IndicesVaultStore(":memory:") as idx_store,
        LiveEvidenceStore(":memory:") as live_store,
    ):
        seed_v03_ledger(ledger)
        ledger.upsert_catalog_urls(
            [
                CatalogUrlEntry(
                    url=gfi_url,
                    source_id="GFI",
                    primary_iso="MX",
                    jurisdictions=("MX",),
                    detected_year=2025,
                    lastmod="2025-10-12",
                    content_type="HTML_PAGE",
                )
            ]
        )
        # Seed GI-TOC criminality & TI-CPI scores to activate may_cover investigative slots
        idx_store.upsert_observations(
            "GITOC-OCI",
            [
                (
                    "GITOC-OCI:MX:2025:criminality_avg",
                    "GITOC-OCI",
                    "MX",
                    "MEX",
                    "Mexico",
                    2025,
                    "criminality_avg",
                    "Criminality",
                    "COMPOSITE",
                    RiskPolarity.HIGHER_IS_HIGHER_RISK.value,
                    7.57,
                    None,
                    None,
                    "https://ocindex.net/country/mexico",
                    "11" * 32,
                    "2025_dataset!D110",
                )
            ],
        )
        idx_store.upsert_observations(
            "TI-CPI",
            [
                (
                    "TI-CPI:MX:2025:cpi_score",
                    "TI-CPI",
                    "MX",
                    "MEX",
                    "Mexico",
                    2025,
                    "cpi_score",
                    "CPI Score",
                    "COMPOSITE_CORRUPTION",
                    RiskPolarity.HIGHER_IS_LOWER_RISK.value,
                    26.0,
                    140,
                    180,
                    "https://www.transparency.org/",
                    "22" * 32,
                    "CPI!G110",
                )
            ],
        )

        extractor = CrawlbergKreuzbergExtractor(fetcher=fake_fetcher, prefer_crawlberg=False)
        lead_fetcher = OnDemandLeadFetcher(
            ledger_store=ledger,
            live_store=live_store,
            extractor=extractor,
            max_fetches_per_slot=2,
            max_fetches_per_run=6,
        )
        orch = SectionResearchOrchestrator(
            preflight_resolver=PreflightTruthResolver(ledger_store=ledger, indices_vault=idx_store),
            validator=FourGateValidator(ledger_store=ledger),
            live_store=live_store,
            lead_fetcher=lead_fetcher,
        )

        specs_dir = REPO_ROOT / "config" / "specs"
        tco_spec = load_subject_map_yaml(
            resolve_section_spec_path("fincen_transnational_criminal_organizations", specs_dir)
        )
        corr_spec = load_subject_map_yaml(resolve_section_spec_path("fincen_corruption", specs_dir))

        deliverables = orch.run_sections("MX", [tco_spec, corr_spec], min_pub_date="2024-01-01")
        tco_rows = {r.slot_id: r for r in deliverables[0].matrix_rows}
        corr_rows = {r.slot_id: r for r in deliverables[1].matrix_rows}

        assert tco_rows["investigative_tbml_iff_and_environmental_tco_typologies"].verdict == SlotVerdict.RESOLVED
        assert "wildlife trafficking" in tco_rows["investigative_tbml_iff_and_environmental_tco_typologies"].validated_fact_claim
        assert corr_rows["cross_border_asset_recovery_and_iff_research"].verdict == SlotVerdict.RESOLVED
        assert "asset recovery" in corr_rows["cross_border_asset_recovery_and_iff_research"].validated_fact_claim

        # GFI article was fetched ONCE across both sections
        article_fetches = [u for u in calls if u == gfi_url]
        assert len(article_fetches) == 1
        assert lead_fetcher.summary.succeeded_snapshots == 1


def test_ondemand_lead_fetcher_logs_waf_and_follows_domestic_fiu_outbound_pdf():
    waf_url = "https://star.worldbank.org/panama-blocked-case"
    fiu_home = "https://www.uaf.gob.pa/"
    fiu_pdf = "https://www.uaf.gob.pa/docs/uaf_annual_report_2025.pdf"

    fiu_home_html = (
        "<html><body><h1>Unidad de Analisis Financiero Panama</h1>"
        "<p>Official Financial Intelligence Unit portal supervising obliged entities and beneficial ownership compliance in Panama.</p>"
        f'<a href="{fiu_pdf}">Download UAF Annual Report 2025</a>'
        "</body></html>"
    ).encode("utf-8")
    # Plain markdown/HTML fallback simulated if pdf header not present, so test doesn't depend on binary PDF bytes
    fiu_report_html = (
        "<html><body><h1>UAF Annual Report 2025</h1>"
        "<h2>Beneficial Ownership Supervision</h2>"
        "<p>In 2025 the FIU imposed administrative penalty sanctions on 18 resident agents for beneficial owner register of companies violations in Panama.</p>"
        "</body></html>"
    ).encode("utf-8")

    fetch_counts: dict[str, int] = {}

    def fake_fetcher(url: str) -> FetchResult:
        fetch_counts[url] = fetch_counts.get(url, 0) + 1
        if url.endswith("/robots.txt"):
            return FetchResult(requested_url=url, final_url=url, status=200, body=b"User-agent: *\nAllow: /\n")
        if url == waf_url:
            return FetchResult(requested_url=url, final_url=url, status=403, body=b"", error="HTTP 403")
        if url == fiu_home:
            return FetchResult(requested_url=url, final_url=url, status=200, body=fiu_home_html)
        if url == fiu_pdf:
            return FetchResult(requested_url=url, final_url=url, status=200, body=fiu_report_html)
        return FetchResult(requested_url=url, final_url=url, status=404, body=b"", error="HTTP 404")

    with (
        AuthorityLedgerStore(":memory:") as ledger,
        IndicesVaultStore(":memory:") as idx_store,
        LiveEvidenceStore(":memory:") as live_store,
    ):
        seed_v03_ledger(ledger)
        idx_store.upsert_observations(
            "GITOC-OCI",
            [
                (
                    "GITOC-OCI:PA:2025:financial_crimes",
                    "GITOC-OCI",
                    "PA",
                    "PAN",
                    "Panama",
                    2025,
                    "financial_crimes",
                    "Financial crimes",
                    "CRIMINAL_MARKETS",
                    RiskPolarity.HIGHER_IS_HIGHER_RISK.value,
                    7.5,
                    None,
                    None,
                    "https://ocindex.net/country/panama",
                    "33" * 32,
                    "2025_dataset!T76",
                )
            ],
        )
        ledger.upsert_catalog_urls(
            [
                CatalogUrlEntry(
                    url=waf_url,
                    source_id="WB-STAR",
                    primary_iso="PA",
                    jurisdictions=("PA",),
                    detected_year=2025,
                    lastmod="2025-05-01",
                    content_type="HTML_PAGE",
                )
            ]
        )
        ledger.upsert_country_authorities(
            [
                CountryAuthorityRecord(
                    authority_id="EGMONT-PA-UAF",
                    jurisdiction_iso="PA",
                    role=CountryAuthorityRole.NATIONAL_FIU,
                    agency_name="Unidad de Analisis Financiero (UAF)",
                    domain="uaf.gob.pa",
                    homepage_url=fiu_home,
                    tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                    vouched_by_source_id="EGMONT-ROSTER",
                )
            ]
        )

        # Monkeypatch extractor so `.pdf` URL uses HTML test fixture cleanly without binary PDF header
        ext = CrawlbergKreuzbergExtractor(fetcher=fake_fetcher, prefer_crawlberg=False)
        orig_fetch = ext.fetch_and_snapshot

        def patched_fetch(url: str, **kwargs):
            if url == fiu_pdf:
                return ext.snapshot_from_markdown(
                    markdown_body=(
                        "# UAF Annual Report 2025\n\n## Beneficial Ownership Supervision\n\n"
                        "In 2025 the FIU imposed administrative penalty sanctions on 18 resident agents "
                        "for beneficial owner register of companies violations in Panama."
                    ),
                    source_url=fiu_pdf,
                    **kwargs,
                )
            return orig_fetch(url, **kwargs)

        ext.fetch_and_snapshot = patched_fetch  # type: ignore[method-assign]

        lead_fetcher = OnDemandLeadFetcher(
            ledger_store=ledger,
            live_store=live_store,
            extractor=ext,
            max_fetches_per_slot=3,
            max_fetches_per_run=6,
        )
        orch = SectionResearchOrchestrator(
            preflight_resolver=PreflightTruthResolver(ledger_store=ledger, indices_vault=idx_store),
            validator=FourGateValidator(ledger_store=ledger),
            live_store=live_store,
            lead_fetcher=lead_fetcher,
        )

        bo_spec = load_subject_map_yaml(
            resolve_section_spec_path("beneficial_ownership_and_transparency", REPO_ROOT / "config" / "specs")
        )
        res = orch.run_section("PA", bo_spec, min_pub_date="2024-01-01")
        bo_rows = {r.slot_id: r for r in res.matrix_rows}

        assert bo_rows["domestic_bo_supervision_posture"].verdict == SlotVerdict.RESOLVED
        assert "administrative penalty" in bo_rows["domestic_bo_supervision_posture"].validated_fact_claim
        assert "DOMESTIC" in bo_rows["domestic_bo_supervision_posture"].tier_and_lens

        # Verify HTTP 403 URL was logged to manual_inventory_queue (UD-012) and negative-cached
        queue = ledger.list_manual_inventory_queue()
        waf_items = [q for q in queue if q.target_url == waf_url]
        assert len(waf_items) == 1
        assert waf_items[0].reason_code == NonReadableReason.HTTP_403_OR_WAF
        assert waf_items[0].escalation_route == EscalationRoute.CHROMIUM_OR_HUMAN
        assert live_store.has_snapshot_for_url(waf_url) is True

        # Re-running does not re-hit negative-cached waf_url
        orch.run_section("PA", bo_spec, min_pub_date="2024-01-01")
        assert fetch_counts[waf_url] == 1


def test_ondemand_lead_fetcher_applies_fatf_high_water_mark_on_delta_metrics():
    with (
        AuthorityLedgerStore(":memory:") as ledger,
        IndicesVaultStore(":memory:") as idx_store,
        LiveEvidenceStore(":memory:") as live_store,
    ):
        seed_v03_ledger(ledger)
        idx_store.upsert_observations(
            "GITOC-OCI",
            [
                (
                    "GITOC-OCI:PA:2025:financial_crimes",
                    "GITOC-OCI",
                    "PA",
                    "PAN",
                    "Panama",
                    2025,
                    "financial_crimes",
                    "Financial crimes",
                    "CRIMINAL_MARKETS",
                    RiskPolarity.HIGHER_IS_HIGHER_RISK.value,
                    7.5,
                    None,
                    None,
                    "https://ocindex.net/country/panama",
                    "33" * 32,
                    "2025_dataset!T76",
                )
            ],
        )
        ledger.upsert_catalog_urls(
            [
                CatalogUrlEntry(
                    url="https://gfintegrity.org/old-2021-cash-smuggling-panama/",
                    source_id="GFI",
                    primary_iso="PA",
                    jurisdictions=("PA",),
                    detected_year=2021,
                    lastmod="2021-05-01",
                    content_type="HTML_PAGE",
                ),
                CatalogUrlEntry(
                    url="https://gfintegrity.org/new-2025-cash-smuggling-panama/",
                    source_id="GFI",
                    primary_iso="PA",
                    jurisdictions=("PA",),
                    detected_year=2025,
                    lastmod="2025-05-01",
                    content_type="HTML_PAGE",
                ),
            ]
        )
        lead_fetcher = OnDemandLeadFetcher(ledger_store=ledger, live_store=live_store)
        tco_spec = load_subject_map_yaml(
            resolve_section_spec_path("fincen_transnational_criminal_organizations", REPO_ROOT / "config" / "specs")
        )
        r32_slot = next(
            s for s in tco_spec.slots if s.slot_id == "multilateral_tco_tbml_and_cash_smuggling_findings"
        )

        dossier = CountryPreflightDossier(
            requested_code="PA",
            canonical_iso2="PA",
            parent_iso2="PA",
            iso3="PAN",
            jurisdiction_name="Panama",
            assessing_body="GAFILAT",
            active_methodology_year=2013,
            available_methodology_years=(2013,),
            fatf_high_water_mark_date="2024-02-15",
            ratings_by_metric={},
            metrics_requiring_web_delta=("R.32",),
            domestic_fius=(),
            domestic_central_banks=(),
            catalog_leads=(),
        )
        leads = lead_fetcher.select_candidate_leads(r32_slot, dossier, min_pub_date="2020-01-01")
        urls = [l.url for l in leads]
        assert "https://gfintegrity.org/new-2025-cash-smuggling-panama/" in urls
        assert "https://gfintegrity.org/old-2021-cash-smuggling-panama/" not in urls
