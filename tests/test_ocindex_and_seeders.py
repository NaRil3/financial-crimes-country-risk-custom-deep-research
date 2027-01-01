"""Unit tests for OC Index Chromium inventory loader and Egmont/BIS country authority seeders."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from fincrime_research.ledger import (
    AuthorityLedgerStore,
    parse_ocindex_xlsx_countries,
    register_ocindex_inventory_in_store,
    seed_bis_central_bank_snapshot,
    seed_egmont_fiu_snapshot,
    seed_v03_ledger,
    to_ocindex_pdf_slug,
    to_ocindex_web_slug,
)
from fincrime_research.models import (
    AuthorityTier,
    CountryAuthorityRole,
    EscalationRoute,
    GateAFailureCode,
    JurisdictionLens,
    ManualInventoryItem,
    NonReadableReason,
    SlotClass,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SEEDERS_DIR = REPO_ROOT / "data" / "seeders"


def test_ocindex_web_vs_pdf_slug_discrepancy_rules():
    # Apostrophes stripped in web slug, converted to underscore in PDF filename
    assert to_ocindex_web_slug("Côte d'Ivoire") == "cote-divoire"
    assert to_ocindex_pdf_slug("Côte d'Ivoire") == "cote_d_ivoire"

    # Punctuation stripped, diacritics folded
    assert to_ocindex_web_slug("Congo, Dem. Rep.") == "congo-dem-rep"
    assert to_ocindex_pdf_slug("Congo, Dem. Rep.") == "congo_dem_rep"
    assert to_ocindex_web_slug("Türkiye") == "turkiye"
    assert to_ocindex_web_slug("St. Vincent and the Grenadines") == "st-vincent-and-the-grenadines"


def test_stdlib_ocindex_xlsx_parser(tmp_path: Path):
    """Verify zero-dependency stdlib `.xlsx` country column parser."""
    xlsx_file = tmp_path / "mini_oc_index.xlsx"
    with zipfile.ZipFile(xlsx_file, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
                      xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheets><sheet name="2025_dataset" sheetId="1" r:id="rId1"/></sheets>
            </workbook>""",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            """<?xml version="1.0" encoding="UTF-8"?>
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rId1" Target="worksheets/sheet1.xml"/>
            </Relationships>""",
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <si><t>Country</t></si>
              <si><t>Panama</t></si>
              <si><t>Côte d'Ivoire</t></si>
            </sst>""",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="C1" t="s"><v>0</v></c></row>
                <row r="2"><c r="C2" t="s"><v>1</v></c></row>
                <row r="3"><c r="C3" t="s"><v>2</v></c></row>
              </sheetData>
            </worksheet>""",
        )
    assert parse_ocindex_xlsx_countries(xlsx_file) == ["Panama", "Côte d'Ivoire"]


def test_all_193_ocindex_countries_map_to_iso_and_resolve_escalation_queue():
    oci_data = json.loads((SEEDERS_DIR / "ocindex_countries.json").read_text(encoding="utf-8"))
    countries = oci_data["countries"]
    assert len(countries) == 193

    with AuthorityLedgerStore(":memory:") as store:
        seed_v03_ledger(store)
        store.log_manual_inventory_item(
            ManualInventoryItem(
                source_id="GITOC-OCI",
                domain="ocindex.net",
                target_url="https://ocindex.net/sitemap.xml",
                reason_code=NonReadableReason.SPA_NON_XML_RESPONSE,
                escalation_route=EscalationRoute.CHROMIUM_HEADLESS,
                detail="SPA HTML shell",
                logged_at="2027-01-01T00:00:00Z",
                http_status=200,
            )
        )
        assert len(store.list_manual_inventory_queue(unresolved_only=True)) == 1

        total_urls = register_ocindex_inventory_in_store(store, countries)
        # 1 bulk XLSX + 3 global report vintages + (193 * 2 web + PDF country URLs) = 390
        assert total_urls == 390
        assert store.list_manual_inventory_queue(unresolved_only=True) == []

        ci_urls = store.query_catalog_urls(jurisdiction_iso="CI", source_ids=["GITOC-OCI"])
        assert {u.url for u in ci_urls} == {
            "https://ocindex.net/country/cote-divoire",
            "https://ocindex.net/assets/downloads/2025/english/ocindex_profile_cote_d_ivoire_2025.pdf",
        }
        vc_urls = store.query_catalog_urls(jurisdiction_iso="VC", source_ids=["GITOC-OCI"])
        assert len(vc_urls) == 2


def test_egmont_and_bis_snapshots_seed_and_sanitize_upstream_bugs():
    with AuthorityLedgerStore(":memory:") as store:
        seed_v03_ledger(store)
        egmont_summary = seed_egmont_fiu_snapshot(store, SEEDERS_DIR / "egmont_fiu_roster.json")
        bis_summary = seed_bis_central_bank_snapshot(store, SEEDERS_DIR / "bis_central_banks.json")

        # 186 total Egmont rows: 175 valid national FIU URLs, 11 missing/invalid (9 empty + Guyana 'FIUGuyana' + Georgia self-link)
        assert egmont_summary.total_rows == 186
        assert egmont_summary.seeded_count == 175
        assert egmont_summary.escalated_count == 11

        # 63 total BIS rows: 63 valid central bank URLs, 0 escalated
        assert bis_summary.total_rows == 63
        assert bis_summary.seeded_count == 63
        assert bis_summary.escalated_count == 0

        # Georgia must NOT have egmontgroup.org seeded as its national FIU domain
        assert store.query_country_authorities("GE", role=CountryAuthorityRole.NATIONAL_FIU) == []

        # Russia carries 'Suspended' status_note parsed from 'Russia *Suspended*'
        ru_fiu = store.query_country_authorities("RU", role=CountryAuthorityRole.NATIONAL_FIU)
        assert len(ru_fiu) == 1
        assert ru_fiu[0].status_note == "Suspended"
        assert ru_fiu[0].domain == "fedsfm.ru"

        # Domestic Gate A validation: Malta's FIAU passes for MT supervisory/statutory slots,
        # fails if cited for another country ('PA'), and fails for supranational compliance_rating slots.
        mt_ok = store.validate_gate_a(
            "https://fiaumalta.org/wp-content/uploads/2026/NRA.pdf",
            minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            slot_class=SlotClass.SUPERVISORY_EFFECTIVENESS,
            jurisdiction_iso="MT",
        )
        assert mt_ok.passed
        assert mt_ok.source_id == "FIU-MT"
        assert mt_ok.lens == JurisdictionLens.DOMESTIC_PRIMARY

        wrong_country = store.validate_gate_a(
            "https://fiaumalta.org/wp-content/uploads/2026/NRA.pdf",
            minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            slot_class=SlotClass.SUPERVISORY_EFFECTIVENESS,
            jurisdiction_iso="PA",
        )
        assert not wrong_country.passed
        assert wrong_country.failure_code == GateAFailureCode.UNRANKED_DOMAIN

        self_rating_blocked = store.validate_gate_a(
            "https://fiaumalta.org/news/r10-compliance",
            minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            slot_class=SlotClass.COMPLIANCE_RATING,
            jurisdiction_iso="MT",
        )
        assert not self_rating_blocked.passed
        assert self_rating_blocked.failure_code == GateAFailureCode.SLOT_CLASS_DISALLOWED
