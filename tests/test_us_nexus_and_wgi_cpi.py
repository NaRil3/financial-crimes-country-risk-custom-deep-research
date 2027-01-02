"""
Unit tests for Milestone M7 (`UD-018`, `LD-015`):
  - High-precision prose country/demonym ISO extraction (`extract_iso_codes_from_text`)
  - Multi-jurisdiction `live_slice_jurisdictions` indexing & `us_nexus` FinCEN/OFAC ingestion
  - Strict Open XML (`purl.oclc.org`) Transparency International CPI (`2012–2025`) ingestion
  - World Bank Worldwide Governance Indicators (`WB-WGI`) REST v2 JSON ingestion & supersession
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from fincrime_research.ingestion import (
    LiveEvidenceStore,
    ingest_us_nexus_entries,
    select_fincen_priority_urls,
    select_ofac_program_urls,
)
from fincrime_research.ledger.harvester import FetchResult
from fincrime_research.ledger.iso_matcher import extract_iso_codes_from_text
from fincrime_research.models import CatalogUrlEntry
from fincrime_research.vault.indices_store import IndicesVaultStore


def test_extract_iso_codes_from_text_handles_demonyms_and_avoids_false_positives() -> None:
    sample = (
        "FinCEN observed malicious cyber actors and woman-owned front companies moving funds "
        "through Chinese money laundering networks, Mexican cartels, Panamanian shell entities, "
        "the UAE, and DPRK procurement networks linked to Iranian aviation suppliers."
    )
    isos = extract_iso_codes_from_text(sample)
    # Must match CN, MX, PA, AE, KP, IR — and NEVER false-match 'ML' from 'malicious' or 'OM' from 'woman'
    assert set(isos) == {"CN", "MX", "PA", "AE", "KP", "IR"}
    assert "ML" not in isos
    assert "OM" not in isos


def test_us_nexus_url_selectors_and_multi_iso_live_store_ingestion() -> None:
    catalog = [
        CatalogUrlEntry(
            url="https://www.fincen.gov/resources/advisories/sar-advisory-key-terms/",
            source_id="US-FINCEN-ADV",
            primary_iso=None,
            jurisdictions=(),
            detected_year=2026,
            lastmod="2026-10-30",
        ),
        CatalogUrlEntry(
            url="https://www.fincen.gov/resources/advisories/fincen-advisory-cmln-2026/",
            source_id="US-FINCEN-ADV",
            primary_iso=None,
            jurisdictions=(),
            detected_year=2026,
            lastmod="2026-06-05",
        ),
        CatalogUrlEntry(
            url="https://ofac.treasury.gov/sanctions-programs-and-country-information/transnational-criminal-organizations/",
            source_id="US-OFAC",
            primary_iso=None,
            jurisdictions=(),
            detected_year=2026,
            lastmod="2026-10-28",
        ),
        CatalogUrlEntry(
            url="https://ofac.treasury.gov/sanctions-programs-and-country-information/paarss/",
            source_id="US-OFAC",
            primary_iso=None,
            jurisdictions=(),
            detected_year=2026,
            lastmod="2026-10-28",
        ),
    ]

    sel_fincen = select_fincen_priority_urls(catalog)
    sel_ofac = select_ofac_program_urls(catalog)
    assert [e.url for e in sel_fincen] == [
        "https://www.fincen.gov/resources/advisories/fincen-advisory-cmln-2026/"
    ]
    assert [e.url for e in sel_ofac] == [
        "https://ofac.treasury.gov/sanctions-programs-and-country-information/transnational-criminal-organizations/"
    ]

    def fake_fetch(url: str) -> FetchResult:
        if url.endswith("/robots.txt"):
            return FetchResult(url, url, 200, b"User-agent: *\nAllow: /\n")
        if "fincen-advisory-cmln" in url:
            html = (
                b"<html><body><h1>Advisory on Transnational Money Laundering</h1>"
                b"<h2>Typologies in Mexico and Panama</h2>"
                b"<p>Chinese money laundering networks launder fentanyl proceeds for Mexican drug "
                b"trafficking organizations and utilize trade-based money laundering through Panama.</p>"
                b"</body></html>"
            )
            return FetchResult(url, url, 200, html)
        if "transnational-criminal-organizations" in url:
            html = (
                b"<html><body><h1>Transnational Criminal Organizations Sanctions</h1>"
                b"<p>OFAC administers sanctions targeting transnational criminal organizations "
                b"operating across Colombia, Venezuela, and Mexico under Executive Order 13581.</p>"
                b"</body></html>"
            )
            return FetchResult(url, url, 200, html)
        return FetchResult(url, url, 404, b"")

    with LiveEvidenceStore(":memory:") as store:
        summary = ingest_us_nexus_entries(
            store,
            fincen_entries=sel_fincen,
            ofac_entries=sel_ofac,
            fetcher=fake_fetch,
        )
        assert summary.fincen_snapshots_fetched == 1
        assert summary.ofac_snapshots_fetched == 1
        assert summary.distinct_jurisdictions_tagged >= 5

        pa_fincen = store.query_slices(jurisdiction_iso="PA", source_ids=["US-FINCEN-ADV"])
        assert len(pa_fincen) == 1
        assert "Panama" in pa_fincen[0].raw_body

        mx_all = store.query_slices(jurisdiction_iso="MX", source_ids=["US-FINCEN-ADV", "US-OFAC"])
        assert {s.source_id for s in mx_all} == {"US-FINCEN-ADV", "US-OFAC"}


def test_ti_cpi_strict_ooxml_timeseries_and_worldbank_wgi_json_ingestion(tmp_path: Path) -> None:
    # Build a Strict Open XML (purl.oclc.org) CPI Timeseries workbook matching TI's exact structure
    cpi_xlsx = tmp_path / "CPI_Strict_Test.xlsx"
    workbook_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <workbook xmlns="http://purl.oclc.org/ooxml/spreadsheetml/main"
              xmlns:r="http://purl.oclc.org/ooxml/officeDocument/relationships">
      <sheets>
        <sheet name="CPI Timeseries 2012 - 2025" sheetId="1" r:id="rId1"/>
      </sheets>
    </workbook>"""
    rels_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
      <Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/>
    </Relationships>"""
    sheet1_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <worksheet xmlns="http://purl.oclc.org/ooxml/spreadsheetml/main">
      <sheetData>
        <row r="1"><c r="A1" t="inlineStr"><is><t>CPI Timeseries</t></is></c></row>
        <row r="4">
          <c r="A4" t="inlineStr"><is><t>Country / Territory</t></is></c>
          <c r="B4" t="inlineStr"><is><t>ISO3</t></is></c>
          <c r="D4" t="inlineStr"><is><t>CPI score 2025</t></is></c>
          <c r="E4" t="inlineStr"><is><t>Rank 2025</t></is></c>
          <c r="H4" t="inlineStr"><is><t>CPI score 2024</t></is></c>
          <c r="I4" t="inlineStr"><is><t>Rank 2024</t></is></c>
        </row>
        <row r="5">
          <c r="A5" t="inlineStr"><is><t>Panama</t></is></c>
          <c r="B5" t="inlineStr"><is><t>PAN</t></is></c>
          <c r="D5"><v>33</v></c>
          <c r="E5"><v>114</v></c>
          <c r="H5"><v>35</v></c>
          <c r="I5"><v>108</v></c>
        </row>
      </sheetData>
    </worksheet>"""
    with zipfile.ZipFile(cpi_xlsx, "w") as zf:
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1_xml)

    wb_payload = json.dumps(
        [
            {"page": 1, "pages": 1, "total": 3},
            [
                {
                    "countryiso3code": "WLD",
                    "country": {"value": "World"},
                    "date": "2024",
                    "value": 0.01,
                },
                {
                    "countryiso3code": "PAN",
                    "country": {"value": "Panama"},
                    "date": "2023",
                    "value": -0.58,
                },
                {
                    "countryiso3code": "PAN",
                    "country": {"value": "Panama"},
                    "date": "2024",
                    "value": -0.62,
                },
                {
                    "countryiso3code": "DNK",
                    "country": {"value": "Denmark"},
                    "date": "2024",
                    "value": 2.37,
                },
            ],
        ]
    ).encode("utf-8")

    with IndicesVaultStore(":memory:") as vault:
        cpi_count = vault.ingest_ti_cpi_workbook(cpi_xlsx)
        assert cpi_count == 2

        active_cpi = vault.query_active_observations("PA", index_ids=["TI-CPI"])
        assert len(active_cpi) == 1
        assert active_cpi[0].vintage_year == 2025
        assert active_cpi[0].numeric_value == 33.0
        assert active_cpi[0].rank_position == 114
        assert active_cpi[0].supersedes_observation_id == "TI-CPI:PA:2024:cpi_score"

        wgi_count = vault.ingest_worldbank_wgi_json(
            wb_payload,
            wb_indicator_code="GOV_WGI_CC.EST",
            source_url="https://api.worldbank.org/v2/country/all/indicator/GOV_WGI_CC.EST?source=3",
        )
        assert wgi_count == 3  # WLD aggregate skipped cleanly

        active_wgi = vault.query_active_observations("PA", index_ids=["WB-WGI"])
        assert len(active_wgi) == 1
        assert active_wgi[0].indicator_id == "control_of_corruption"
        assert active_wgi[0].vintage_year == 2024
        assert active_wgi[0].numeric_value == -0.62
        assert active_wgi[0].rank_position == 2  # Denmark #1 (2.37), Panama #2 (-0.62)
        assert active_wgi[0].supersedes_observation_id == "WB-WGI:PA:2023:control_of_corruption"


def test_multi_country_table_prevents_cross_row_country_bleed() -> None:
    """
    Ensure a multi-country FinCEN Advisories pipe table containing an Iranian proliferation row
    and a Mexican fentanyl row resolves PF ONLY for Iran (not Mexico) and DTO ONLY for Mexico (not Iran).
    """
    from fincrime_research.ingestion import CrawlbergKreuzbergExtractor, slice_us_nexus_snapshot
    from fincrime_research.ledger import AuthorityLedgerStore, seed_v03_ledger
    from fincrime_research.models import AuthorityTier, SlotVerdict
    from fincrime_research.orchestrator import SectionResearchOrchestrator
    from fincrime_research.specs import load_taxonomy_specs
    from fincrime_research.validation import FourGateValidator
    from fincrime_research.vault import PreflightTruthResolver

    md_table = (
        "# FinCEN Advisories Index\n\n"
        "| Advisory ID | Subject |\n"
        "| --- | --- |\n"
        "| FIN-2026-Alert006 | Countering Iranian commercial aviation proliferation procurement networks |\n"
        "| FIN-2025-Alert001 | Illicit fentanyl precursor trafficking by Mexican drug cartels |\n"
    )
    snap = CrawlbergKreuzbergExtractor().snapshot_from_markdown(
        md_table,
        source_url="https://www.fincen.gov/resources/advisories/index-test",
        source_id="US-FINCEN-ADV",
        authority_tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        pub_date="2026-09-08",
    )

    with AuthorityLedgerStore(":memory:") as ledger, LiveEvidenceStore(":memory:") as live:
        seed_v03_ledger(ledger)
        live.save_snapshot_and_slices(snap, slice_us_nexus_snapshot(snap))
        orch = SectionResearchOrchestrator(
            preflight_resolver=PreflightTruthResolver(ledger_store=ledger),
            validator=FourGateValidator(ledger_store=ledger),
            live_store=live,
        )
        specs = {
            s.section_id: s
            for s in load_taxonomy_specs(include_baselines=False, include_fincen_priorities=True)
        }
        pf_spec = specs["fincen_proliferation_financing"]
        dto_spec = specs["fincen_drug_trafficking_organizations"]

        ir_pf = {r.slot_id: r for r in orch.run_section("IR", pf_spec, "2024-01-01").matrix_rows}
        mx_pf = {r.slot_id: r for r in orch.run_section("MX", pf_spec, "2024-01-01").matrix_rows}
        assert ir_pf["us_nexus_pf_fincen_ofac_incsr"].verdict == SlotVerdict.RESOLVED
        assert "Iranian" in ir_pf["us_nexus_pf_fincen_ofac_incsr"].validated_fact_claim
        assert mx_pf["us_nexus_pf_fincen_ofac_incsr"].verdict == SlotVerdict.UNPUBLISHED_GAP

        mx_dto = {r.slot_id: r for r in orch.run_section("MX", dto_spec, "2024-01-01").matrix_rows}
        ir_dto = {r.slot_id: r for r in orch.run_section("IR", dto_spec, "2024-01-01").matrix_rows}
        assert mx_dto["us_nexus_dto_fentanyl_kingpin_incsr"].verdict == SlotVerdict.RESOLVED
        assert "Mexican" in mx_dto["us_nexus_dto_fentanyl_kingpin_incsr"].validated_fact_claim
        assert ir_dto["us_nexus_dto_fentanyl_kingpin_incsr"].verdict == SlotVerdict.UNPUBLISHED_GAP
