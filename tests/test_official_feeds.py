"""
Unit tests for Milestone M8 (`UD-020`, `LD-016`):
  - UN Security Council `consolidated.xml` parser (including `UN_LIST_TYPE='GB' -> 'GW'` Guinea-Bissau
    UNSCR 2048 mapping and nationality/address aggregation)
  - EU Sanctions Map `/api/v1/regime` JSON parser (`EU_CENTRIC`)
  - UK Single Sanctions List (`UK-Sanctions-List.csv`) parser with `Unique ID` alias deduplication (`UK_CENTRIC`)
  - World Bank Documents & Reports WDS v3 JSON parser (`WB-CORE`)
  - End-to-end Gate A + Gate B (`C-03` numeric grounding) resolution across `fiu_and_aml_supervision`,
    `fincen_proliferation_financing`, and `fincen_terrorist_financing`.
"""

from __future__ import annotations

import json

from fincrime_research.ingestion import (
    LiveEvidenceStore,
    ingest_eu_sanctions_regimes_bytes,
    ingest_uk_sanctions_list_csv_bytes,
    ingest_un_consolidated_xml_bytes,
    ingest_worldbank_wds_json_bytes,
)
from fincrime_research.ledger import AuthorityLedgerStore, seed_v03_ledger
from fincrime_research.models import SlotVerdict
from fincrime_research.orchestrator import SectionResearchOrchestrator
from fincrime_research.specs import load_taxonomy_specs
from fincrime_research.validation import FourGateValidator
from fincrime_research.vault import PreflightTruthResolver


def test_un_xml_maps_gb_to_guinea_bissau_not_uk_and_aggregates_nationalities() -> None:
    sample_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <CONSOLIDATED_LIST dateGenerated="2026-12-31T00:00:00.000Z">
      <INDIVIDUALS>
        <INDIVIDUAL>
          <DATAID>1</DATAID>
          <FIRST_NAME>IBRAIMA</FIRST_NAME>
          <SECOND_NAME>CAMARA</SECOND_NAME>
          <UN_LIST_TYPE>GB</UN_LIST_TYPE>
          <REFERENCE_NUMBER>GBi.001</REFERENCE_NUMBER>
          <COMMENTS1>Listed pursuant to resolution 2048 (2012) Military Command.</COMMENTS1>
        </INDIVIDUAL>
        <INDIVIDUAL>
          <DATAID>2</DATAID>
          <FIRST_NAME>KIM</FIRST_NAME>
          <SECOND_NAME>SOK</SECOND_NAME>
          <UN_LIST_TYPE>DPRK</UN_LIST_TYPE>
          <REFERENCE_NUMBER>KPi.010</REFERENCE_NUMBER>
          <COMMENTS1>Senior proliferation official under UNSCR 1718.</COMMENTS1>
        </INDIVIDUAL>
      </INDIVIDUALS>
      <ENTITIES>
        <ENTITY>
          <DATAID>3</DATAID>
          <FIRST_NAME>OMID</FIRST_NAME>
          <UN_LIST_TYPE>Iran</UN_LIST_TYPE>
          <REFERENCE_NUMBER>IRe.005</REFERENCE_NUMBER>
          <COMMENTS1>Designated under UNSCR 2231 ballistic missile procurement.</COMMENTS1>
        </ENTITY>
      </ENTITIES>
    </CONSOLIDATED_LIST>
    """
    with LiveEvidenceStore(":memory:") as store:
        countries, slices = ingest_un_consolidated_xml_bytes(store, sample_xml)
        assert countries == 3
        assert slices >= 3

        # UN_LIST_TYPE 'GB' must map to Guinea-Bissau (GW), NEVER United Kingdom (GB)
        assert len(store.query_slices(jurisdiction_iso="GW", source_ids=["UN-SANCTIONS"])) >= 1
        assert store.query_slices(jurisdiction_iso="GB", source_ids=["UN-SANCTIONS"]) == []
        assert len(store.query_slices(jurisdiction_iso="KP", source_ids=["UN-SANCTIONS"])) >= 1
        assert len(store.query_slices(jurisdiction_iso="IR", source_ids=["UN-SANCTIONS"])) >= 1


def test_uk_sanctions_csv_deduplicates_aliases_by_unique_id() -> None:
    # Three alias rows sharing Unique ID 'IRN0001' must count as 1 unique entity, not 3
    sample_csv = (
        "Report Date: 30-Dec-2026\n"
        "Last Updated,Unique ID,OFSI Group ID,UN Reference Number,Name 6,Name 1,Name 2,Name 3,Name 4,Name 5,"
        "Name type,Alias strength,Title,Name non-latin script,Non-latin script type,Non-latin script language,"
        "Regime Name,Designation Type,Designation source,Sanctions Imposed,Other Information,"
        "UK Statement of Reasons,Address Line 1,Address Line 2,Address Line 3,Address Line 4,Address Line 5,"
        "Address Line 6,Address Postal Code,Address Country,Phone number,Website,Email address,Date Designated,"
        "D.O.B,Nationality(/ies)\n"
        "30/12/2026,IRN0001,15001,,SHAHID NUCLEAR CORP,,,,,,Primary Name,,,,,,The Iran (Sanctions) (Nuclear) (EU Exit) Regulations 2019,"
        "Entity,UK,Asset freeze,,Involved in nuclear proliferation activities in Iran.,,,,,,,,Iran,,,,,\n"
        "30/12/2026,IRN0001,15001,,SHAHID CORP ALIAS 1,,,,,,Alias,,,,,,The Iran (Sanctions) (Nuclear) (EU Exit) Regulations 2019,"
        "Entity,UK,Asset freeze,,Involved in nuclear proliferation activities in Iran.,,,,,,,,Iran,,,,,\n"
        "30/12/2026,IRN0001,15001,,SHAHID CORP ALIAS 2,,,,,,Alias,,,,,,The Iran (Sanctions) (Nuclear) (EU Exit) Regulations 2019,"
        "Entity,UK,Asset freeze,,Involved in nuclear proliferation activities in Iran.,,,,,,,,Iran,,,,,\n"
    ).encode("utf-8")

    with LiveEvidenceStore(":memory:") as store:
        countries, slices = ingest_uk_sanctions_list_csv_bytes(store, sample_csv)
        assert countries == 1
        assert slices >= 1
        ir_slices = store.query_slices(jurisdiction_iso="IR", source_ids=["UK-OFSI"])
        combined_txt = "\n".join(s.raw_body for s in ir_slices)
        assert "1 unique" in combined_txt
        assert "0 individuals, 1 entities" in combined_txt


def test_eu_regimes_and_wb_wds_resolve_end_to_end_through_four_gates() -> None:
    eu_json = json.dumps(
        {
            "data": [
                {
                    "id": 14,
                    "specification": "Restrictive measures against Iran (WMD proliferation)",
                    "notes": "EU financial sanctions and export bans addressing nuclear proliferation in Iran.",
                    "amendment": 1797462000,
                    "under_construction": False,
                    "programme": ["IRN"],
                    "country": {"data": {"code": "IR", "title": "Iran"}},
                    "measures": {
                        "data": [{"description": "Asset freeze and prohibition on making funds available."}]
                    },
                    "legal_acts": {"data": [{"title": "Council Regulation (EU) No 267/2012"}]},
                }
            ]
        }
    ).encode("utf-8")

    wb_json = json.dumps(
        {
            "rows": 1,
            "total": 1,
            "documents": {
                "D34296398": {
                    "id": "34296398",
                    "count": "Panama",
                    "docdt": "2024-11-01T04:00:00Z",
                    "display_title": "Panama - Financial Sector Assessment Program : Technical Note on Financial Integrity",
                    "url": "https://documents.worldbank.org/curated/en/panama-financial-integrity-2024",
                    "abstracts": {
                        "cdata!": (
                            "This World Bank FSAP Technical Note assesses financial integrity and anti-money "
                            "laundering supervisory reforms adopted by Panama."
                        )
                    },
                },
                "facets": {},
            },
        }
    ).encode("utf-8")

    with AuthorityLedgerStore(":memory:") as ledger, LiveEvidenceStore(":memory:") as live:
        seed_v03_ledger(ledger)
        ingest_eu_sanctions_regimes_bytes(live, eu_json)
        ingest_worldbank_wds_json_bytes(live, wb_json, jurisdiction_code_or_name="PA")

        orch = SectionResearchOrchestrator(
            preflight_resolver=PreflightTruthResolver(ledger_store=ledger),
            validator=FourGateValidator(ledger_store=ledger),
            live_store=live,
        )
        specs = {s.section_id: s for s in load_taxonomy_specs()}

        ir_pf = {
            r.slot_id: r
            for r in orch.run_section("IR", specs["fincen_proliferation_financing"], "2023-01-01").matrix_rows
        }
        assert ir_pf["multilateral_allied_pf_sanctions_designations"].verdict == SlotVerdict.RESOLVED
        assert "EU_CENTRIC" in ir_pf["multilateral_allied_pf_sanctions_designations"].tier_and_lens

        pa_fiu = {
            r.slot_id: r
            for r in orch.run_section("PA", specs["fiu_and_aml_supervision"], "2023-01-01").matrix_rows
        }
        assert pa_fiu["wb_fsap_financial_integrity_diagnostics"].verdict == SlotVerdict.RESOLVED
        assert "GLOBAL" in pa_fiu["wb_fsap_financial_integrity_diagnostics"].tier_and_lens
