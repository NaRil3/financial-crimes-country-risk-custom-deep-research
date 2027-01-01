"""Portable unit tests for IndicesVaultStore (`UD-013`, `UD-014`, `LD-011`)."""

from __future__ import annotations

import zipfile
from pathlib import Path

from fincrime_research.ledger import AuthorityLedgerStore, seed_v03_ledger
from fincrime_research.vault import IndicesVaultStore, PreflightTruthResolver, RiskPolarity


def _build_synthetic_ocindex_xlsx(path: Path) -> Path:
    """
    Create a two-vintage (`2021_dataset` + `2025_dataset`) workbook including
    the real 2021 GI-TOC header quirks (`'Criminality avg,'` and `'Resilience'`).
    """
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
                      xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheets>
                <sheet name="2025_dataset" sheetId="1" r:id="rId1"/>
                <sheet name="2021_dataset" sheetId="2" r:id="rId2"/>
              </sheets>
            </workbook>""",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            """<?xml version="1.0" encoding="UTF-8"?>
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rId1" Target="worksheets/sheet1.xml"/>
              <Relationship Id="rId2" Target="worksheets/sheet2.xml"/>
            </Relationships>""",
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <si><t>Continent</t></si>
              <si><t>Region</t></si>
              <si><t>Country</t></si>
              <si><t>Criminality avg.</t></si>
              <si><t>Financial crimes</t></si>
              <si><t>Resilience avg.</t></si>
              <si><t>Anti-money laundering</t></si>
              <si><t>Criminality avg,</t></si>
              <si><t>Resilience</t></si>
              <si><t>Panama</t></si>
            </sst>""",
        )
        # 2025_dataset
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c>
                  <c r="D1" t="s"><v>3</v></c><c r="E1" t="s"><v>4</v></c><c r="F1" t="s"><v>5</v></c>
                  <c r="G1" t="s"><v>6</v></c>
                </row>
                <row r="2">
                  <c r="C2" t="s"><v>9</v></c>
                  <c r="D2"><v>6.98</v></c>
                  <c r="E2"><v>7.50</v></c>
                  <c r="F2"><v>4.54</v></c>
                  <c r="G2"><v>4.50</v></c>
                </row>
              </sheetData>
            </worksheet>""",
        )
        # 2021_dataset (uses 'Criminality avg,' [7] and 'Resilience' [8])
        zf.writestr(
            "xl/worksheets/sheet2.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c>
                  <c r="D1" t="s"><v>7</v></c><c r="F1" t="s"><v>8</v></c><c r="G1" t="s"><v>6</v></c>
                </row>
                <row r="2">
                  <c r="C2" t="s"><v>9</v></c>
                  <c r="D2"><v>6.68</v></c>
                  <c r="F2"><v>4.38</v></c>
                  <c r="G2"><v>4.00</v></c>
                </row>
              </sheetData>
            </worksheet>""",
        )
    return path


def test_ocindex_vintage_supersession_polarity_and_cell_anchors(tmp_path: Path):
    xlsx = _build_synthetic_ocindex_xlsx(tmp_path / "ocindex.xlsx")

    with IndicesVaultStore(":memory:") as store:
        count = store.ingest_ocindex_workbook(xlsx)
        assert count == 7

        active = {o.indicator_id: o for o in store.query_active_observations("PA")}
        assert set(active.keys()) == {
            "criminality_avg",
            "financial_crimes",
            "resilience_avg",
            "anti_money_laundering",
        }

        crim = active["criminality_avg"]
        assert crim.vintage_year == 2025
        assert crim.numeric_value == 6.98
        assert crim.polarity == RiskPolarity.HIGHER_IS_HIGHER_RISK
        assert crim.cell_anchor == "2025_dataset!D2"
        assert crim.supersedes_observation_id == "GITOC-OCI:PA:2021:criminality_avg"
        assert crim.evidence_id == "EV-IDX-GITOC-OCI:PA:2025:criminality_avg"

        # Resilience / AML indicators must carry inverted polarity (higher = stronger resilience)
        aml = active["anti_money_laundering"]
        assert aml.polarity == RiskPolarity.HIGHER_IS_LOWER_RISK
        assert aml.supersedes_observation_id == "GITOC-OCI:PA:2021:anti_money_laundering"

        # Verify 2021 -> 2025 chronological trajectory across normalized 'Resilience' -> 'resilience_avg'
        traj = store.get_indicator_trajectory("Panama", "GITOC-OCI", "resilience_avg")
        assert [(t.vintage_year, t.numeric_value, t.is_superseded) for t in traj] == [
            (2021, 4.38, True),
            (2025, 4.54, False),
        ]


def test_generic_csv_ingester_and_preflight_dossier_integration(tmp_path: Path):
    cpi_csv = tmp_path / "ti_cpi.csv"
    cpi_csv.write_text(
        "Country,Year,Rank,CPI Score\nMalta,2023,55,51\nMalta,2025,59,46\n",
        encoding="utf-8",
    )

    with AuthorityLedgerStore(":memory:") as ledger, IndicesVaultStore(":memory:") as idx_store:
        seed_v03_ledger(ledger)
        inserted = idx_store.ingest_generic_tabular_index_csv(
            cpi_csv,
            index_id="TI-CPI",
            source_url="https://www.transparency.org/en/cpi/2025",
            country_column="Country",
            year_column="Year",
            rank_column="Rank",
            indicator_columns={
                "CPI Score": ("cpi_score", "COMPOSITE", RiskPolarity.HIGHER_IS_LOWER_RISK)
            },
        )
        assert inserted == 2

        resolver = PreflightTruthResolver(ledger_store=ledger, indices_vault=idx_store)
        dossier = resolver.build_country_dossier("MT")

        assert len(dossier.active_index_observations) == 1
        obs = dossier.active_index_observations[0]
        assert obs.index_id == "TI-CPI"
        assert obs.vintage_year == 2025
        assert obs.numeric_value == 46.0
        assert obs.rank_position == 59
        assert obs.polarity == RiskPolarity.HIGHER_IS_LOWER_RISK
        assert obs.supersedes_observation_id == "TI-CPI:MT:2023:cpi_score"
