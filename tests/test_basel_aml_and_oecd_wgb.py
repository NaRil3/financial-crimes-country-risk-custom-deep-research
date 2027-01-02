"""
Deterministic unit tests for Milestone M9 (`UD-022`, `LD-017`):
  1. Basel AML Index (`BASEL-AML`) Public Edition PDF layout parser + multi-domain CSV/XLSX loader
  2. OECD Working Group on Bribery (`OECD-WGB`) Phase 1-4 Crossref cataloger, supersession graph,
     Gate A `oecd-ilibrary.org` validation, and end-to-end Subject Map resolution.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from fincrime_research.ingestion.live_store import LiveEvidenceStore
from fincrime_research.ledger import (
    AuthorityLedgerStore,
    ingest_oecd_wgb_catalog_snapshots,
    ingest_oecd_wgb_report_file,
    parse_oecd_wgb_crossref_items,
    register_oecd_wgb_catalog_in_store,
    seed_v03_ledger,
)
from fincrime_research.models import AuthorityTier, JurisdictionLens, SlotVerdict, SlotClass
from fincrime_research.orchestrator import SectionResearchOrchestrator
from fincrime_research.specs import load_subject_map_yaml, resolve_section_spec_path
from fincrime_research.validation import FourGateValidator
from fincrime_research.vault import (
    IndicesVaultStore,
    PreflightTruthResolver,
    RiskPolarity,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_minimal_xlsx(xlsx_path: Path, sheet_name: str, rows: list[list[str]]) -> None:
    """Create a minimal standards-compliant Transitional OOXML .xlsx file for deterministic testing."""
    content_types = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>"""
    root_rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""
    wb_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets>
</workbook>"""
    wb_rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>"""

    row_xml_parts = []
    for r_idx, row in enumerate(rows, start=1):
        cells_xml = []
        for c_idx, val in enumerate(row):
            col_letter = chr(ord("A") + c_idx)
            ref = f"{col_letter}{r_idx}"
            try:
                float(val)
                is_num = r_idx > 1 and c_idx >= 2
            except ValueError:
                is_num = False
            if is_num:
                cells_xml.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                cells_xml.append(f'<c r="{ref}" t="inlineStr"><is><t>{val}</t></is></c>')
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml_parts)}</sheetData></worksheet>'
    )

    with zipfile.ZipFile(xlsx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def test_basel_aml_public_ranking_layout_and_narrative_guard():
    sample_layout = (
        "Basel AML Index 2025\x0c"
        "                         5 Scores and rankings                         25\n"
        "     Ranking                    Country                   Score\n"
        "          1                     Myanmar                  8.18   ↗        51        Panama        5.83   ↘\n"
        "          2                       Haiti                  8.12   ↗        95         Malta        5.15   ↘\n"
        "          3          Dem. Republic of the Congo          7.63   ↘        11   Republic of the Congo  7.27   ↘\n"
    )
    with IndicesVaultStore(":memory:") as store:
        count = store.ingest_basel_aml_public_ranking_text(
            sample_layout,
            source_sha256="deadbeef" * 8,
        )
        assert count == 6
        cd_obs = store.query_active_observations("CD", index_ids=["BASEL-AML"])
        cg_obs = store.query_active_observations("CG", index_ids=["BASEL-AML"])
        assert cd_obs[0].numeric_value == pytest.approx(7.63)
        assert cg_obs[0].numeric_value == pytest.approx(7.27)

        pa_obs = store.query_active_observations("PA", index_ids=["BASEL-AML"])
        assert len(pa_obs) == 1
        assert pa_obs[0].numeric_value == pytest.approx(5.83)
        assert pa_obs[0].rank_position == 51
        assert pa_obs[0].rank_total_countries == 6
        assert pa_obs[0].polarity == RiskPolarity.HIGHER_IS_HIGHER_RISK
        assert pa_obs[0].evidence_id == "EV-IDX-BASEL-AML:PA:2025:overall_risk"
        assert "Scores and rankings p.2" in pa_obs[0].cell_anchor

        # 2026+ narrative-only 'Beyond the score' PDF without embedded 'Scores and rankings' table
        narrative_only = "Basel AML Index 2026\x0cAccess the full data -> Expert Edition"
        with pytest.raises(ValueError, match="Beyond the score"):
            store.ingest_basel_aml_public_ranking_text(
                narrative_only,
                source_sha256="feedface" * 8,
            )


def test_basel_aml_tabular_csv_and_xlsx_multidomain_supersession(tmp_path: Path):
    csv_2024 = tmp_path / "basel_2024.csv"
    csv_2024.write_text(
        "Jurisdiction,ISO3,Rank,Overall score,Quality of AML/CFT/CPF Framework,Corruption and Fraud Risks\n"
        "Panama,PAN,44,6.01,5.75,6.20\n"
        "Mexico,MEX,68,5.48,5.10,6.05\n",
        encoding="utf-8",
    )

    xlsx_2025 = tmp_path / "basel_2025.xlsx"
    _write_minimal_xlsx(
        xlsx_2025,
        "Basel_2025",
        [
            [
                "Country",
                "ISO",
                "Ranking",
                "Overall risk score",
                "Quality of AML/CFT/CPF Framework",
                "Corruption and Bribery Risk",
                "Financial Transparency and Standards",
            ],
            ["Panama", "PA", "51", "5.83", "5.40", "6.12", "5.90"],
            ["Mexico", "MX", "71", "5.52", "5.18", "6.10", "5.44"],
        ],
    )

    with IndicesVaultStore(":memory:") as store:
        c24 = store.ingest_basel_aml_tabular(csv_2024, vintage_year=2024)
        assert c24 == 6  # 2 countries * 3 indicators
        c25 = store.ingest_basel_aml_tabular(xlsx_2025)
        assert c25 == 8  # 2 countries * 4 indicators (year auto-detected from sheet Basel_2025)

        traj = store.get_indicator_trajectory("PA", "BASEL-AML", "overall_risk")
        assert [t.vintage_year for t in traj] == [2024, 2025]
        assert traj[0].is_superseded is True
        assert traj[1].is_superseded is False
        assert traj[1].supersedes_observation_id == "BASEL-AML:PA:2024:overall_risk"
        assert traj[1].cell_anchor == "Basel_2025!D2"


def test_oecd_wgb_crossref_supersession_and_end_to_end_resolution(tmp_path: Path):
    sample_crossref_items = [
        {
            "DOI": "10.1787/134aa959-en",
            "title": ["Implementing the OECD Anti-Bribery Convention Phase 3 Follow-Up Report: Mexico"],
            "published": {"date-parts": [[2014, 6, 23]]},
        },
        {
            "DOI": "10.1787/1f003c23-en",
            "title": ["Implementing the OECD Anti-Bribery Convention Phase 4 Report: Mexico"],
            "published": {"date-parts": [[2018, 10, 10]]},
        },
        {
            "DOI": "10.1787/9999aaaa-en",
            "title": ["Implementing the OECD Anti-Bribery Convention Phase 4 Two-Year Follow-Up Report: Mexico"],
            "published": {"date-parts": [[2021, 10, 15]]},
        },
        {
            "DOI": "10.1787/07a7d515-en",
            "title": ["OECD Anti-Bribery Convention Phase 4 Report on the Slovak Republic"],
            "published": {"date-parts": [[2024, 10, 24]]},
        },
        {
            "DOI": "10.1787/5f5142f8-en",
            "title": [
                "Phase 2 Report: Russian Federation – Report on the Application of the Convention on Combating Bribery of Foreign Public Officials"
            ],
            "published": {"date-parts": [[2013, 10, 15]]},
        },
        {
            "DOI": "10.1787/guide001-en",
            "title": ["OECD Anti-Bribery Convention Phase 4 Monitoring Guide"],
            "published": {"date-parts": [[2020, 1, 1]]},
        },
    ]

    records = parse_oecd_wgb_crossref_items(sample_crossref_items)
    assert len(records) == 5  # Monitoring Guide excluded
    isos = {r.jurisdiction_iso2 for r in records}
    assert isos == {"MX", "SK", "RU"}

    mx_recs = [r for r in records if r.jurisdiction_iso2 == "MX"]
    mx_p3 = next(r for r in mx_recs if r.phase_number == 3)
    mx_p4_main = next(r for r in mx_recs if r.phase_number == 4 and r.report_kind == "MAIN_REPORT")
    mx_p4_fu = next(r for r in mx_recs if r.phase_number == 4 and r.report_kind == "FOLLOW_UP")
    assert mx_p3.is_superseded is True
    assert mx_p4_main.is_superseded is False
    assert mx_p4_main.supersedes_eval_id == mx_p3.eval_id
    assert mx_p4_fu.is_superseded is False

    md_report = tmp_path / "mx_p4_excerpt.md"
    md_report.write_text(
        "## Foreign Bribery Enforcement\n\nMexico opened 14 foreign bribery investigations during Phase 4 monitoring.\n",
        encoding="utf-8",
    )

    with (
        AuthorityLedgerStore(":memory:") as ledger,
        IndicesVaultStore(":memory:") as idx_store,
        LiveEvidenceStore(":memory:") as live_store,
    ):
        seed_v03_ledger(ledger)
        # Gate A approves oecd-ilibrary.org as OECD-WGB (T1, GLOBAL_MULTILATERAL)
        ga = ledger.validate_gate_a(
            mx_p4_main.canonical_url,
            minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            slot_class=SlotClass.SUPERVISORY_EFFECTIVENESS,
        )
        assert ga.passed is True
        assert ga.source_id == "OECD-WGB"
        assert ga.lens == JurisdictionLens.GLOBAL_MULTILATERAL

        cat_cnt = register_oecd_wgb_catalog_in_store(ledger, records)
        assert cat_cnt == 5
        assert len(ledger.query_catalog_urls(jurisdiction_iso="MX", source_ids=["OECD-WGB"])) == 3

        p_cnt, s_cnt = ingest_oecd_wgb_catalog_snapshots(live_store, records)
        assert p_cnt == 3
        assert s_cnt >= 3

        extra_slices = ingest_oecd_wgb_report_file(
            live_store,
            md_report,
            jurisdiction_code_or_name="MX",
            phase_label="Phase 4",
            pub_date="2018-10-10",
        )
        assert extra_slices >= 1

        # Seed OC Index AML resilience + Basel AML score for MX to test may_cover activation
        idx_store.upsert_observations(
            "GITOC-OCI",
            [
                (
                    "GITOC-OCI:MX:2025:anti_money_laundering",
                    "GITOC-OCI",
                    "MX",
                    "MEX",
                    "Mexico",
                    2025,
                    "anti_money_laundering",
                    "Anti-money laundering",
                    "RESILIENCE",
                    RiskPolarity.HIGHER_IS_LOWER_RISK.value,
                    4.5,
                    None,
                    None,
                    "https://ocindex.net/country/mexico",
                    "aa" * 32,
                    "2025_dataset!AI110",
                )
            ],
        )
        idx_store.ingest_basel_aml_public_ranking_text(
            "Basel AML Index 2025\x0cScores and rankings\nRanking Country Score\n71 Mexico 5.52\n",
            source_sha256="bb" * 32,
        )

        resolver = PreflightTruthResolver(
            ledger_store=ledger,
            fatf_vault=None,
            indices_vault=idx_store,
        )
        validator = FourGateValidator(ledger_store=ledger)
        orch = SectionResearchOrchestrator(
            preflight_resolver=resolver,
            validator=validator,
            live_store=live_store,
        )

        specs_dir = REPO_ROOT / "config" / "specs"
        fiu_spec = load_subject_map_yaml(resolve_section_spec_path("fiu_and_aml_supervision", specs_dir))
        fiu_deliv = orch.run_section("MX", fiu_spec, min_pub_date="2022-01-01")
        basel_row = next(r for r in fiu_deliv.matrix_rows if r.slot_id == "basel_aml_overall_risk_score")
        assert basel_row.verdict == SlotVerdict.RESOLVED
        assert "5.52" in basel_row.validated_fact_claim

        # Verify OECD-WGB slot resolves under IN_FORCE_VERIFIED even when min_pub_date is 2022-01-01
        corr_spec = load_subject_map_yaml(resolve_section_spec_path("fincen_corruption", specs_dir))
        corr_deliv = orch.run_section("MX", corr_spec, min_pub_date="2022-01-01")
        oecd_row = next(
            r for r in corr_deliv.matrix_rows if r.slot_id == "oecd_wgb_foreign_bribery_monitoring_phase"
        )
        assert oecd_row.verdict == SlotVerdict.RESOLVED
        assert "Phase 4" in oecd_row.validated_fact_claim
