"""
Clean-room SQLite Risk & Governance Indices Vault (`indices_vault.db` — `UD-013`, `UD-014`).

Stores multi-vintage structured risk indices (GI-TOC Global Organized Crime Index,
Transparency International CPI, Basel AML Index, Tax Justice Network FSI/CTHI, and
World Bank Worldwide Governance Indicators) with:
  - Indicator-level risk polarity (`HIGHER_IS_HIGHER_RISK` vs `HIGHER_IS_LOWER_RISK`)
  - Exact cell/row anchors (`2025_dataset!T135`, `row 12 col cpi_score`) & SHA-256 hashes
  - Deterministic `EV-IDX-<observation_id>` Evidence IDs
  - Automatic SQL chronological supersession (`is_superseded`, `supersedes_observation_id`)
    mirroring `fatf_rag.db` so latest truth and historical trajectories resolve in `<2 ms`
    with zero LLM calls.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import sqlite3
import subprocess  # nosec B404 - used exclusively for fixed-argv pdftotext layout extraction
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from fincrime_research.ledger.harvester import SinglePassFetcher, urllib_single_pass_fetch
from fincrime_research.ledger.iso_matcher import (
    ISO3_TO_ISO2,
    resolve_country_label_to_iso,
    resolve_jurisdiction_codes,
)
from fincrime_research.ledger.ocindex import OCINDEX_BULK_XLSX_URL
from fincrime_research.security import (
    normalize_ooxml_member_path,
    safe_xml_fromstring,
    safe_zip_read,
)

TI_CPI_DEFAULT_XLSX_URL = "https://images.transparencycdn.org/images/CPI2025_Results.xlsx"

WB_WGI_INDICATORS: dict[str, tuple[str, str, str]] = {
    "GOV_WGI_CC.EST": (
        "control_of_corruption",
        "Control of Corruption (-2.5 to +2.5)",
        "GOVERNANCE_ESTIMATE",
    ),
    "GOV_WGI_RL.EST": (
        "rule_of_law",
        "Rule of Law (-2.5 to +2.5)",
        "GOVERNANCE_ESTIMATE",
    ),
    "GOV_WGI_RQ.EST": (
        "regulatory_quality",
        "Regulatory Quality (-2.5 to +2.5)",
        "GOVERNANCE_ESTIMATE",
    ),
    "GOV_WGI_GE.EST": (
        "government_effectiveness",
        "Government Effectiveness (-2.5 to +2.5)",
        "GOVERNANCE_ESTIMATE",
    ),
    "GOV_WGI_PV.EST": (
        "political_stability_no_violence",
        "Political Stability & Absence of Violence/Terrorism (-2.5 to +2.5)",
        "GOVERNANCE_ESTIMATE",
    ),
    "GOV_WGI_VA.EST": (
        "voice_and_accountability",
        "Voice and Accountability (-2.5 to +2.5)",
        "GOVERNANCE_ESTIMATE",
    ),
}

# Canonical Basel AML Index (`BASEL-AML`, 0.0–10.0, HIGHER_IS_HIGHER_RISK) indicators:
# Public Edition PDF/tables expose `overall_risk`; Expert/Public tabular exports also expose
# up to 5 institutional risk domains.
BASEL_AML_INDICATORS: dict[str, tuple[str, str]] = {
    "overall_risk": ("Basel AML Index Overall Risk Score (0-10)", "COMPOSITE_AML_RISK"),
    "aml_cft_cpf_framework": (
        "Quality of AML/CFT/CPF Framework (0-10)",
        "DOMAIN_AML_FRAMEWORK",
    ),
    "corruption_and_fraud_risks": (
        "Corruption and Fraud / Bribery Risks (0-10)",
        "DOMAIN_CORRUPTION_FRAUD",
    ),
    "financial_transparency_and_standards": (
        "Financial Transparency and Standards (0-10)",
        "DOMAIN_FINANCIAL_TRANSPARENCY",
    ),
    "public_transparency_and_accountability": (
        "Public Transparency and Accountability (0-10)",
        "DOMAIN_PUBLIC_TRANSPARENCY",
    ),
    "political_and_legal_risks": (
        "Political and Legal Risks (0-10)",
        "DOMAIN_POLITICAL_LEGAL",
    ),
}

_BASEL_PDF_ENTRY_RE = re.compile(
    r"(?<!\d)(\d{1,3})\s+([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\s.,'’()-]+?)\s+(\d\.\d{2})"
    r"(?:\s+[↗↘—○])?(?=\s{2,}\d{1,3}\s+|\s*$)"
)


def _match_basel_header_to_indicator(header_raw: str) -> str | None:
    hl = re.sub(r"\s+", " ", header_raw.lower()).strip()
    if hl in {"score", "overall score", "overall risk score", "overall_risk", "basel aml score"} or (
        "overall" in hl and "score" in hl
    ):
        return "overall_risk"
    if "aml" in hl and ("framework" in hl or "quality" in hl):
        return "aml_cft_cpf_framework"
    if "corruption" in hl and ("fraud" in hl or "bribery" in hl or "risk" in hl):
        return "corruption_and_fraud_risks"
    if "financial" in hl and "transparency" in hl:
        return "financial_transparency_and_standards"
    if "public" in hl and ("transparency" in hl or "accountability" in hl):
        return "public_transparency_and_accountability"
    if "political" in hl and ("legal" in hl or "risk" in hl):
        return "political_and_legal_risks"
    return None


def parse_basel_aml_public_ranking_text(
    layout_text: str,
    *,
    vintage_year: int | None = None,
) -> tuple[int, list[tuple[int, str, str, str | None, float, str]]]:
    """
    Deterministically parse a `pdftotext -layout` extraction of a Basel AML Index Public Edition
    PDF report containing the *Scores and rankings* 2-column table.

    Returns `(detected_year, [(rank, raw_country, iso2, iso3, score, cell_anchor), ...])`.
    Raises `ValueError` if no *Scores and rankings* table is present (e.g., 2026+ *Beyond the score*
    narrative PDFs where full jurisdiction rankings moved to tabular/online exports).
    """
    resolved_year = vintage_year
    if resolved_year is None:
        ym = re.search(r"Basel\s+AML\s+Index\s+(20\d{2})", layout_text[:6000], re.IGNORECASE)
        if ym:
            resolved_year = int(ym.group(1))
        else:
            raise ValueError(
                "Could not auto-detect Basel AML Index vintage year from PDF text; pass vintage_year explicitly."
            )

    pages = layout_text.split("\x0c")
    extracted: list[tuple[int, str, str, str | None, float, str]] = []
    seen_isos: set[str] = set()

    for page_no, page_text in enumerate(pages, start=1):
        if (
            "Scores and rankings" not in page_text
            or "Ranking" not in page_text
            or "Country" not in page_text
            or "Score" not in page_text
        ):
            continue
        for line_no, line in enumerate(page_text.splitlines(), start=1):
            for match in _BASEL_PDF_ENTRY_RE.finditer(line):
                rank_val = int(match.group(1))
                cname = re.sub(r"\s+", " ", match.group(2)).strip()
                score_val = round(float(match.group(3)), 4)
                iso2 = resolve_country_label_to_iso(cname)
                if not iso2:
                    try:
                        _, iso2, _ = resolve_jurisdiction_codes(cname)
                    except ValueError:
                        continue
                _, canonical_iso2, iso3 = resolve_jurisdiction_codes(iso2)
                if canonical_iso2 in seen_isos:
                    continue
                seen_isos.add(canonical_iso2)
                anchor = f"Scores and rankings p.{page_no}:L{line_no} (Rank {rank_val})"
                extracted.append((rank_val, cname, canonical_iso2, iso3, score_val, anchor))

    if not extracted:
        raise ValueError(
            "No 'Scores and rankings' jurisdiction table found in Basel AML Index PDF. "
            "Note: Starting with the 2026 'Beyond the score' narrative report, full jurisdiction "
            "rankings are distributed via Basel AML Index CSV/XLSX exports (--basel-aml-csv / --basel-aml-xlsx)."
        )

    extracted.sort(key=lambda r: (r[0], r[2]))
    return resolved_year, extracted


def _xml_local_tag(elem: ET.Element) -> str:
    return elem.tag.split("}", 1)[-1] if "}" in elem.tag else elem.tag


class RiskPolarity(str, Enum):
    """Explicit score directionality so high resilience/CPI is never confused with high risk."""

    HIGHER_IS_HIGHER_RISK = "HIGHER_IS_HIGHER_RISK"
    HIGHER_IS_LOWER_RISK = "HIGHER_IS_LOWER_RISK"


@dataclass(frozen=True)
class IndexDefinition:
    index_id: str
    ledger_source_id: str
    name: str
    publisher: str
    scale_min: float
    scale_max: float
    default_polarity: RiskPolarity
    release_cadence: str


@dataclass(frozen=True)
class IndexObservationRecord:
    """Single cell-anchored numeric index observation with deterministic Evidence ID."""

    observation_id: str
    index_id: str
    jurisdiction_iso2: str
    jurisdiction_iso3: str | None
    country_label_raw: str
    vintage_year: int
    indicator_id: str
    indicator_label: str
    indicator_category: str
    polarity: RiskPolarity
    numeric_value: float
    scale_min: float
    scale_max: float
    source_url: str
    source_sha256: str
    cell_anchor: str
    rank_position: int | None = None
    rank_total_countries: int | None = None
    supersedes_observation_id: str | None = None
    is_superseded: bool = False

    @property
    def evidence_id(self) -> str:
        return f"EV-IDX-{self.observation_id}"


DEFAULT_INDEX_DEFINITIONS: tuple[IndexDefinition, ...] = (
    IndexDefinition(
        index_id="GITOC-OCI",
        ledger_source_id="GITOC-OCI",
        name="Global Organized Crime Index",
        publisher="Global Initiative Against Transnational Organized Crime",
        scale_min=1.0,
        scale_max=10.0,
        default_polarity=RiskPolarity.HIGHER_IS_HIGHER_RISK,
        release_cadence="BIENNIAL",
    ),
    IndexDefinition(
        index_id="TI-CPI",
        ledger_source_id="TI-CPI",
        name="Corruption Perceptions Index (CPI)",
        publisher="Transparency International",
        scale_min=0.0,
        scale_max=100.0,
        default_polarity=RiskPolarity.HIGHER_IS_LOWER_RISK,
        release_cadence="ANNUAL",
    ),
    IndexDefinition(
        index_id="BASEL-AML",
        ledger_source_id="BASEL-AML",
        name="Basel AML Index (Public Edition)",
        publisher="Basel Institute on Governance",
        scale_min=0.0,
        scale_max=10.0,
        default_polarity=RiskPolarity.HIGHER_IS_HIGHER_RISK,
        release_cadence="ANNUAL",
    ),
    IndexDefinition(
        index_id="TJN-FSI",
        ledger_source_id="TJN-FSI",
        name="Financial Secrecy Index (FSI)",
        publisher="Tax Justice Network",
        scale_min=0.0,
        scale_max=100.0,
        default_polarity=RiskPolarity.HIGHER_IS_HIGHER_RISK,
        release_cadence="BIENNIAL",
    ),
    IndexDefinition(
        index_id="TJN-CTHI",
        ledger_source_id="TJN-FSI",
        name="Corporate Tax Haven Index (CTHI)",
        publisher="Tax Justice Network",
        scale_min=0.0,
        scale_max=100.0,
        default_polarity=RiskPolarity.HIGHER_IS_HIGHER_RISK,
        release_cadence="BIENNIAL",
    ),
    IndexDefinition(
        index_id="WB-WGI",
        ledger_source_id="WB-WGI",
        name="Worldwide Governance Indicators (WGI)",
        publisher="World Bank",
        scale_min=-2.5,
        scale_max=2.5,
        default_polarity=RiskPolarity.HIGHER_IS_LOWER_RISK,
        release_cadence="ANNUAL",
    ),
)

INDICES_DDL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS index_definitions (
    index_id TEXT PRIMARY KEY,
    ledger_source_id TEXT NOT NULL,
    name TEXT NOT NULL,
    publisher TEXT NOT NULL,
    scale_min REAL NOT NULL,
    scale_max REAL NOT NULL,
    default_polarity TEXT NOT NULL CHECK (
        default_polarity IN ('HIGHER_IS_HIGHER_RISK', 'HIGHER_IS_LOWER_RISK')
    ),
    release_cadence TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS index_observations (
    observation_id TEXT PRIMARY KEY,
    index_id TEXT NOT NULL REFERENCES index_definitions(index_id) ON DELETE CASCADE,
    jurisdiction_iso2 TEXT NOT NULL,
    jurisdiction_iso3 TEXT,
    country_label_raw TEXT NOT NULL,
    vintage_year INTEGER NOT NULL,
    indicator_id TEXT NOT NULL,
    indicator_label TEXT NOT NULL,
    indicator_category TEXT NOT NULL,
    polarity TEXT NOT NULL CHECK (
        polarity IN ('HIGHER_IS_HIGHER_RISK', 'HIGHER_IS_LOWER_RISK')
    ),
    numeric_value REAL NOT NULL,
    rank_position INTEGER,
    rank_total_countries INTEGER,
    source_url TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    cell_anchor TEXT NOT NULL,
    supersedes_observation_id TEXT REFERENCES index_observations(observation_id),
    is_superseded INTEGER NOT NULL DEFAULT 0 CHECK (is_superseded IN (0, 1)),
    UNIQUE (index_id, jurisdiction_iso2, vintage_year, indicator_id)
);

CREATE INDEX IF NOT EXISTS idx_index_obs_lookup
    ON index_observations (jurisdiction_iso2, is_superseded, index_id, indicator_id);

CREATE INDEX IF NOT EXISTS idx_index_obs_trajectory
    ON index_observations (index_id, jurisdiction_iso2, indicator_id, vintage_year);
"""

# Canonical normalization of GI-TOC column headers across 2021, 2023, and 2025 sheets
# (resolves 2021 header typos like 'Criminality avg,' and 'Resilience' -> 'resilience_avg').
_OCINDEX_HEADER_OVERRIDES: dict[str, str] = {
    "criminality_avg": "criminality_avg",
    "criminal_markets_avg": "criminal_markets_avg",
    "criminal_actors": "criminal_actors_avg",
    "criminal_actors_avg": "criminal_actors_avg",
    "resilience": "resilience_avg",
    "resilience_avg": "resilience_avg",
}

_OCINDEX_ACTORS: frozenset[str] = frozenset(
    {
        "criminal_actors_avg",
        "mafia_style_groups",
        "criminal_networks",
        "state_embedded_actors",
        "foreign_actors",
        "private_sector_actors",
    }
)

_OCINDEX_RESILIENCE: frozenset[str] = frozenset(
    {
        "resilience_avg",
        "political_leadership_and_governance",
        "government_transparency_and_accountability",
        "international_cooperation",
        "national_policies_and_laws",
        "judicial_system_and_detention",
        "law_enforcement",
        "territorial_integrity",
        "anti_money_laundering",
        "economic_regulatory_capacity",
        "victim_and_witness_support",
        "prevention",
        "non_state_actors",
    }
)


def normalize_indicator_slug(raw_header: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", raw_header.strip().lower()).strip("_")
    return _OCINDEX_HEADER_OVERRIDES.get(slug, slug)


def classify_ocindex_indicator(indicator_id: str) -> tuple[str, RiskPolarity]:
    """Return `(indicator_category, RiskPolarity)` for a GI-TOC Organized Crime Index column."""
    if indicator_id in _OCINDEX_RESILIENCE:
        cat = "COMPOSITE_RESILIENCE" if indicator_id == "resilience_avg" else "RESILIENCE"
        return cat, RiskPolarity.HIGHER_IS_LOWER_RISK
    if indicator_id == "criminality_avg":
        return "COMPOSITE_CRIMINALITY", RiskPolarity.HIGHER_IS_HIGHER_RISK
    if indicator_id == "criminal_markets_avg":
        return "COMPOSITE_MARKETS", RiskPolarity.HIGHER_IS_HIGHER_RISK
    if indicator_id in _OCINDEX_ACTORS:
        cat = "COMPOSITE_ACTORS" if indicator_id == "criminal_actors_avg" else "CRIMINAL_ACTOR"
        return cat, RiskPolarity.HIGHER_IS_HIGHER_RISK
    return "CRIMINAL_MARKET", RiskPolarity.HIGHER_IS_HIGHER_RISK


def _col_letters_to_index(letters: str) -> int:
    """Convert Excel column letters (`'A' -> 0`, `'Z' -> 25`, `'AA' -> 26`, `'AM' -> 38`)."""
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


class IndicesVaultStore:
    """SQLite store and deterministic vintage supersession engine for structured risk indices."""

    def __init__(
        self,
        db_path: Path | str = ":memory:",
        read_only: bool = False,
        seed_definitions: bool = True,
    ) -> None:
        self.db_path = str(db_path)
        self.read_only = read_only
        if read_only and self.db_path != ":memory:":
            p = Path(self.db_path)
            if not p.is_file():
                raise FileNotFoundError(f"Indices Vault DB not found: {p}")
            self._conn = sqlite3.connect(f"file:{p.resolve().as_posix()}?mode=ro", uri=True)
        else:
            if self.db_path != ":memory:":
                Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(self.db_path)
            if self.db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL;")
            self._conn.executescript(INDICES_DDL)
        self._conn.row_factory = sqlite3.Row
        if not read_only and seed_definitions:
            self.upsert_index_definitions(DEFAULT_INDEX_DEFINITIONS)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> IndicesVaultStore:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def upsert_index_definitions(self, definitions: Iterable[IndexDefinition]) -> int:
        count = 0
        with self._conn:
            for d in definitions:
                self._conn.execute(
                    """
                    INSERT INTO index_definitions (
                        index_id, ledger_source_id, name, publisher,
                        scale_min, scale_max, default_polarity, release_cadence
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(index_id) DO UPDATE SET
                        ledger_source_id = excluded.ledger_source_id,
                        name = excluded.name,
                        publisher = excluded.publisher,
                        scale_min = excluded.scale_min,
                        scale_max = excluded.scale_max,
                        default_polarity = excluded.default_polarity,
                        release_cadence = excluded.release_cadence
                    """,
                    (
                        d.index_id,
                        d.ledger_source_id,
                        d.name,
                        d.publisher,
                        d.scale_min,
                        d.scale_max,
                        d.default_polarity.value,
                        d.release_cadence,
                    ),
                )
                count += 1
        return count

    def _reconcile_supersession_for_index(self, index_id: str) -> None:
        """
        Deterministically recompute `is_superseded` and `supersedes_observation_id`
        across all chronological vintages for `index_id` (mirroring `fatf_rag.db`).
        """
        rows = self._conn.execute(
            """
            SELECT observation_id, jurisdiction_iso2, indicator_id, vintage_year
            FROM index_observations
            WHERE index_id = ?
            ORDER BY jurisdiction_iso2 ASC, indicator_id ASC, vintage_year ASC
            """,
            (index_id,),
        ).fetchall()

        updates: list[tuple[str | None, int, str]] = []
        n = len(rows)
        for i, row in enumerate(rows):
            key = (row["jurisdiction_iso2"], row["indicator_id"])
            prev_id = (
                rows[i - 1]["observation_id"]
                if i > 0 and (rows[i - 1]["jurisdiction_iso2"], rows[i - 1]["indicator_id"]) == key
                else None
            )
            has_newer = (
                i + 1 < n
                and (rows[i + 1]["jurisdiction_iso2"], rows[i + 1]["indicator_id"]) == key
            )
            updates.append((prev_id, 1 if has_newer else 0, row["observation_id"]))

        self._conn.executemany(
            """
            UPDATE index_observations
            SET supersedes_observation_id = ?, is_superseded = ?
            WHERE observation_id = ?
            """,
            updates,
        )

    def upsert_observations(
        self,
        index_id: str,
        observations: Sequence[tuple],
    ) -> int:
        """Bulk upsert observations for `index_id` and reconcile multi-vintage supersession."""
        with self._conn:
            # Clear self-FK pointers before upserting to allow clean vintage insertions in any order
            self._conn.executemany(
                """
                INSERT INTO index_observations (
                    observation_id, index_id, jurisdiction_iso2, jurisdiction_iso3,
                    country_label_raw, vintage_year, indicator_id, indicator_label,
                    indicator_category, polarity, numeric_value, rank_position,
                    rank_total_countries, source_url, source_sha256, cell_anchor,
                    supersedes_observation_id, is_superseded
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0)
                ON CONFLICT(observation_id) DO UPDATE SET
                    numeric_value = excluded.numeric_value,
                    indicator_label = excluded.indicator_label,
                    indicator_category = excluded.indicator_category,
                    polarity = excluded.polarity,
                    rank_position = excluded.rank_position,
                    rank_total_countries = excluded.rank_total_countries,
                    source_url = excluded.source_url,
                    source_sha256 = excluded.source_sha256,
                    cell_anchor = excluded.cell_anchor
                """,
                observations,
            )
            self._reconcile_supersession_for_index(index_id)
        return len(observations)

    def ingest_ocindex_workbook(
        self,
        xlsx_path: Path | str,
        source_url: str = OCINDEX_BULK_XLSX_URL,
    ) -> int:
        """
        Parse all `*_dataset` vintage sheets (`2021_dataset`, `2023_dataset`, `2025_dataset`)
        from `global_oc_index.xlsx` using stdlib `zipfile` + `xml.etree.ElementTree`.
        """
        path = Path(xlsx_path)
        raw_bytes = path.read_bytes()
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

        ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"

        batch: list[tuple] = []

        with zipfile.ZipFile(path, "r") as zf:
            shared_strings: list[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                sst_root = safe_xml_fromstring(safe_zip_read(zf, "xl/sharedStrings.xml"))
                for si in sst_root.findall("main:si", ns):
                    shared_strings.append(
                        "".join(t.text or "" for t in si.findall(".//main:t", ns))
                    )

            wb_root = safe_xml_fromstring(safe_zip_read(zf, "xl/workbook.xml"))
            rels_root = safe_xml_fromstring(safe_zip_read(zf, "xl/_rels/workbook.xml.rels"))
            rid_to_target = {
                rel.attrib["Id"]: normalize_ooxml_member_path(rel.attrib["Target"])
                for rel in rels_root
                if "Id" in rel.attrib and "Target" in rel.attrib
            }

            dataset_sheets: list[tuple[int, str, str]] = []
            for sheet in wb_root.findall(".//main:sheet", ns):
                name = sheet.attrib.get("name", "")
                m = re.match(r"^(\d{4})_dataset$", name)
                if not m:
                    continue
                vintage = int(m.group(1))
                rid = sheet.attrib.get(rel_ns, "")
                target = rid_to_target.get(rid, "")
                if not target:
                    continue
                dataset_sheets.append((vintage, name, target))

            dataset_sheets.sort(key=lambda item: item[0])

            for vintage_year, sheet_name, sheet_xml_path in dataset_sheets:
                sheet_root = safe_xml_fromstring(safe_zip_read(zf, sheet_xml_path))
                headers_by_col: dict[int, tuple[str, str, str, RiskPolarity]] = {}

                rows = sheet_root.findall(".//main:sheetData/main:row", ns)
                total_countries = max(0, len(rows) - 1)

                for row in rows:
                    r_num = row.attrib.get("r", "")
                    row_cells: dict[int, tuple[str, str]] = {}

                    for cell in row.findall("main:c", ns):
                        ref = cell.attrib.get("r", "")
                        col_letters = "".join(ch for ch in ref if ch.isalpha())
                        col_idx = _col_letters_to_index(col_letters)
                        c_type = cell.attrib.get("t", "")
                        v_elem = cell.find("main:v", ns)
                        if c_type == "s" and v_elem is not None and v_elem.text is not None:
                            val = shared_strings[int(v_elem.text)].strip()
                        elif c_type == "inlineStr":
                            val = "".join(t.text or "" for t in cell.findall(".//main:t", ns)).strip()
                        elif v_elem is not None and v_elem.text is not None:
                            val = v_elem.text.strip()
                        else:
                            val = ""
                        row_cells[col_idx] = (ref, val)

                    if r_num == "1":
                        # Column 0 = Continent, 1 = Region, 2 = Country, 3..N = Indicators
                        for col_idx, (_, hdr_text) in row_cells.items():
                            if col_idx < 3 or not hdr_text:
                                continue
                            ind_id = normalize_indicator_slug(hdr_text)
                            cat, pol = classify_ocindex_indicator(ind_id)
                            headers_by_col[col_idx] = (ind_id, hdr_text.rstrip(",").strip(), cat, pol)
                        continue

                    country_cell = row_cells.get(2)
                    if not country_cell or not country_cell[1]:
                        continue
                    country_raw = country_cell[1]
                    iso2, _, iso3 = resolve_jurisdiction_codes(country_raw)

                    for col_idx, (ind_id, ind_label, cat, pol) in headers_by_col.items():
                        cell_entry = row_cells.get(col_idx)
                        if not cell_entry or not cell_entry[1]:
                            continue
                        cell_ref, val_str = cell_entry
                        num_val = round(float(val_str), 4)
                        obs_id = f"GITOC-OCI:{iso2}:{vintage_year}:{ind_id}"
                        batch.append(
                            (
                                obs_id,
                                "GITOC-OCI",
                                iso2,
                                iso3,
                                country_raw,
                                vintage_year,
                                ind_id,
                                ind_label,
                                cat,
                                pol.value,
                                num_val,
                                None,
                                total_countries,
                                source_url,
                                sha256,
                                f"{sheet_name}!{cell_ref}",
                            )
                        )

        return self.upsert_observations("GITOC-OCI", batch)

    def ingest_ti_cpi_workbook(
        self,
        xlsx_path: Path | str,
        source_url: str = TI_CPI_DEFAULT_XLSX_URL,
    ) -> int:
        """
        Parse Transparency International's official CPI `.xlsx` workbook (e.g. `CPI2025_Results.xlsx`)
        using namespace-agnostic stdlib XML/ZIP (supporting both Strict `purl.oclc.org` and
        Transitional `schemas.openxmlformats.org` OOXML namespaces).

        Prefers the multi-vintage `CPI Timeseries*` worksheet (`2012..2025`) when present,
        falling back to single-vintage `CPI*` worksheets.
        """
        path = Path(xlsx_path)
        raw_bytes = path.read_bytes()
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

        with zipfile.ZipFile(path, "r") as zf:
            shared_strings: list[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                sst_root = safe_xml_fromstring(safe_zip_read(zf, "xl/sharedStrings.xml"))
                for si in sst_root:
                    if _xml_local_tag(si) == "si":
                        shared_strings.append(
                            "".join(
                                el.text or "" for el in si.iter() if _xml_local_tag(el) == "t"
                            )
                        )

            wb_root = safe_xml_fromstring(safe_zip_read(zf, "xl/workbook.xml"))
            rels_root = safe_xml_fromstring(safe_zip_read(zf, "xl/_rels/workbook.xml.rels"))
            rid_to_target = {
                rel.attrib["Id"]: normalize_ooxml_member_path(rel.attrib["Target"])
                for rel in rels_root
                if "Id" in rel.attrib and "Target" in rel.attrib
            }

            sheets: list[tuple[str, str]] = []
            for el in wb_root.iter():
                if _xml_local_tag(el) != "sheet":
                    continue
                sh_name = el.attrib.get("name", "")
                rid = next(
                    (v for k, v in el.attrib.items() if k.endswith("}id") or k == "id"),
                    "",
                )
                target = rid_to_target.get(rid, "")
                if sh_name and target and target in zf.namelist():
                    sheets.append((sh_name, target))

            timeseries_sheets = [s for s in sheets if "timeseries" in s[0].lower()]
            chosen_sheets = timeseries_sheets[:1] if timeseries_sheets else sheets[:1]
            if not chosen_sheets:
                raise ValueError(f"No readable CPI worksheets found in {path}")

            raw_records: list[tuple[str, str, str | None, str, int, float, int | None, str]] = []

            for sheet_name, sheet_xml_path in chosen_sheets:
                sheet_root = safe_xml_fromstring(safe_zip_read(zf, sheet_xml_path))
                all_rows = [el for el in sheet_root.iter() if _xml_local_tag(el) == "row"]

                header_col_country: int | None = None
                header_col_iso3: int | None = None
                score_cols_by_year: dict[int, int] = {}
                rank_cols_by_year: dict[int, int] = {}

                for row_el in all_rows:
                    row_cells: dict[int, tuple[str, str]] = {}
                    for cell in row_el:
                        if _xml_local_tag(cell) != "c":
                            continue
                        ref = cell.attrib.get("r", "")
                        col_letters = "".join(ch for ch in ref if ch.isalpha())
                        if not col_letters:
                            continue
                        col_idx = _col_letters_to_index(col_letters)
                        c_type = cell.attrib.get("t", "")
                        v_el = next((x for x in cell if _xml_local_tag(x) == "v"), None)
                        if c_type == "s" and v_el is not None and v_el.text is not None:
                            val = shared_strings[int(v_el.text)].strip()
                        elif c_type == "inlineStr":
                            val = "".join(
                                x.text or "" for x in cell.iter() if _xml_local_tag(x) == "t"
                            ).strip()
                        elif v_el is not None and v_el.text is not None:
                            val = v_el.text.strip()
                        else:
                            val = ""
                        row_cells[col_idx] = (ref, val)

                    if header_col_country is None:
                        vals_low = {idx: v.lower() for idx, (_, v) in row_cells.items() if v}
                        if any("country" in v for v in vals_low.values()) and any(
                            "cpi" in v and "score" in v for v in vals_low.values()
                        ):
                            for idx, raw_hdr in ((i, row_cells[i][1]) for i in row_cells):
                                hl = raw_hdr.lower().strip()
                                if "country" in hl:
                                    header_col_country = idx
                                elif hl == "iso3":
                                    header_col_iso3 = idx
                                else:
                                    m_sc = re.search(
                                        r"cpi\s*(?:(\d{4})\s*score|score\s*(\d{4}))", hl
                                    )
                                    if m_sc:
                                        yr = int(m_sc.group(1) or m_sc.group(2))
                                        score_cols_by_year[yr] = idx
                                        continue
                                    m_rk = re.fullmatch(r"rank(?:\s*(\d{4}))?", hl)
                                    if m_rk:
                                        if m_rk.group(1):
                                            rank_cols_by_year[int(m_rk.group(1))] = idx
                                        elif len(score_cols_by_year) == 1:
                                            only_yr = next(iter(score_cols_by_year))
                                            rank_cols_by_year[only_yr] = idx
                        continue

                    raw_country = row_cells.get(header_col_country, ("", ""))[1]
                    raw_iso3 = (
                        row_cells.get(header_col_iso3, ("", ""))[1].upper()
                        if header_col_iso3 is not None
                        else ""
                    )
                    if not raw_country and not raw_iso3:
                        continue

                    resolved: tuple[str, str, str | None] | None = None
                    for token in (raw_iso3, raw_country):
                        if not token:
                            continue
                        try:
                            resolved = resolve_jurisdiction_codes(token)
                            break
                        except ValueError:
                            continue
                    if resolved is None:
                        continue
                    _, iso2, iso3 = resolved

                    for yr, sc_col in sorted(score_cols_by_year.items()):
                        cell_ref, raw_sc = row_cells.get(sc_col, ("", ""))
                        if not raw_sc:
                            continue
                        try:
                            num_val = round(float(raw_sc), 4)
                        except ValueError:
                            continue

                        rk_val: int | None = None
                        rk_col = rank_cols_by_year.get(yr)
                        if rk_col is not None:
                            raw_rk = row_cells.get(rk_col, ("", ""))[1]
                            try:
                                rk_val = int(float(raw_rk))
                            except ValueError:
                                rk_val = None

                        raw_records.append(
                            (
                                iso2,
                                iso3,
                                raw_country or iso2,
                                yr,
                                num_val,
                                rk_val,
                                f"{sheet_name}!{cell_ref}",
                            )
                        )

        totals_by_year: dict[int, int] = {}
        for _, _, _, yr, _, _, _ in raw_records:
            totals_by_year[yr] = totals_by_year.get(yr, 0) + 1

        batch: list[tuple] = []
        for iso2, iso3, label, yr, num_val, rk_val, anchor in raw_records:
            obs_id = f"TI-CPI:{iso2}:{yr}:cpi_score"
            batch.append(
                (
                    obs_id,
                    "TI-CPI",
                    iso2,
                    iso3,
                    label,
                    yr,
                    "cpi_score",
                    "Corruption Perceptions Index Score (0-100)",
                    "COMPOSITE_CORRUPTION",
                    RiskPolarity.HIGHER_IS_LOWER_RISK.value,
                    num_val,
                    rk_val,
                    totals_by_year.get(yr),
                    source_url,
                    sha256,
                    anchor,
                )
            )
        return self.upsert_observations("TI-CPI", batch)

    def ingest_worldbank_wgi_json(
        self,
        raw_json_bytes: bytes,
        wb_indicator_code: str,
        source_url: str,
    ) -> int:
        """
        Parse a single World Bank REST v2 indicator JSON payload (`[metadata, records]`)
        for Source `3` (*Worldwide Governance Indicators*) into `WB-WGI` observations.
        """
        if wb_indicator_code not in WB_WGI_INDICATORS:
            raise ValueError(f"Unsupported World Bank WGI indicator code: {wb_indicator_code!r}")
        ind_id, ind_label, ind_cat = WB_WGI_INDICATORS[wb_indicator_code]
        sha256 = hashlib.sha256(raw_json_bytes).hexdigest()

        parsed = json.loads(raw_json_bytes.decode("utf-8"))
        if not isinstance(parsed, list) or len(parsed) < 2 or not isinstance(parsed[1], list):
            raise ValueError("Unexpected World Bank v2 JSON payload structure.")

        per_year_entries: dict[int, list[tuple[str, str, str, float, int]]] = {}
        for idx, rec in enumerate(parsed[1]):
            if not isinstance(rec, dict) or rec.get("value") is None:
                continue
            iso3 = str(rec.get("countryiso3code") or "").strip().upper()
            if iso3 not in ISO3_TO_ISO2:
                continue  # Skip World Bank regional/income aggregates (WLD, AFE, ECS, etc.)
            date_str = str(rec.get("date") or "").strip()
            if not date_str.isdigit():
                continue
            yr = int(date_str)
            val = round(float(rec["value"]), 4)
            country_name = str((rec.get("country") or {}).get("value") or iso3).strip()
            iso2 = ISO3_TO_ISO2[iso3]
            per_year_entries.setdefault(yr, []).append((iso2, iso3, country_name, val, idx))

        batch: list[tuple] = []
        for yr, items in sorted(per_year_entries.items()):
            # Higher WGI governance estimate (+2.5) = stronger governance / lower risk (Rank 1)
            ranked = sorted(items, key=lambda x: (-x[3], x[0]))
            total_c = len(ranked)
            for rank_pos, (iso2, iso3, country_name, val, rec_idx) in enumerate(ranked, start=1):
                obs_id = f"WB-WGI:{iso2}:{yr}:{ind_id}"
                batch.append(
                    (
                        obs_id,
                        "WB-WGI",
                        iso2,
                        iso3,
                        country_name,
                        yr,
                        ind_id,
                        ind_label,
                        ind_cat,
                        RiskPolarity.HIGHER_IS_LOWER_RISK.value,
                        val,
                        rank_pos,
                        total_c,
                        source_url,
                        sha256,
                        f"{wb_indicator_code}[{rec_idx}] ({yr})",
                    )
                )

        return self.upsert_observations("WB-WGI", batch)

    def ingest_basel_aml_public_ranking_text(
        self,
        layout_text: str,
        *,
        source_sha256: str,
        vintage_year: int | None = None,
        source_url: str = "https://index.baselgovernance.org/ranking",
    ) -> int:
        """Ingest parsed Basel AML Index Public Edition *Scores and rankings* text into `BASEL-AML`."""
        yr, rows = parse_basel_aml_public_ranking_text(layout_text, vintage_year=vintage_year)
        total_ranked = len(rows)
        ind_label, ind_cat = BASEL_AML_INDICATORS["overall_risk"]
        batch: list[tuple] = []
        for rank_val, cname, iso2, iso3, score_val, anchor in rows:
            obs_id = f"BASEL-AML:{iso2}:{yr}:overall_risk"
            batch.append(
                (
                    obs_id,
                    "BASEL-AML",
                    iso2,
                    iso3,
                    cname,
                    yr,
                    "overall_risk",
                    ind_label,
                    ind_cat,
                    RiskPolarity.HIGHER_IS_HIGHER_RISK.value,
                    score_val,
                    rank_val,
                    total_ranked,
                    source_url,
                    source_sha256,
                    anchor,
                )
            )
        return self.upsert_observations("BASEL-AML", batch)

    def ingest_basel_aml_public_pdf(
        self,
        pdf_path: Path | str,
        *,
        vintage_year: int | None = None,
        source_url: str = "https://index.baselgovernance.org/ranking",
    ) -> int:
        """
        Extract layout-preserved text from a user-supplied Basel AML Index Public Edition PDF
        (`CC BY-NC-ND 4.0` — kept out of the Apache-2.0 Git repository per `UD-009` / `LD-017`)
        using `pdftotext -layout` and ingest all ranked jurisdictions into `BASEL-AML`.
        """
        path = Path(pdf_path)
        raw_bytes = path.read_bytes()
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

        pdftotext_bin = shutil.which("pdftotext")
        if not pdftotext_bin:
            raise RuntimeError(
                "System 'pdftotext' (poppler-utils) is required for layout-accurate Basel AML PDF table parsing; "
                "alternatively convert the table to CSV and use ingest_basel_aml_tabular()."
            )
        proc = subprocess.run(  # nosec B603 - fixed binary resolved via shutil.which, no shell
            [pdftotext_bin, "-layout", str(path), "-"],
            check=True,
            capture_output=True,
            text=True,
        )
        return self.ingest_basel_aml_public_ranking_text(
            proc.stdout,
            source_sha256=sha256,
            vintage_year=vintage_year,
            source_url=source_url,
        )

    def ingest_basel_aml_tabular(
        self,
        file_path: Path | str,
        *,
        vintage_year: int | None = None,
        source_url: str = "https://index.baselgovernance.org/ranking",
    ) -> int:
        """
        Ingest a user-supplied Basel AML Index `.csv` or `.xlsx` file (Public or Expert Edition),
        supporting `overall_risk` plus any of the 5 institutional risk domain columns on the
        `0.0–10.0` (`HIGHER_IS_HIGHER_RISK`) scale.
        """
        path = Path(file_path)
        raw_bytes = path.read_bytes()
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        suffix = path.suffix.lower()

        # Normalize rows into: list of (sheet_or_src, row_idx, dict[col_idx, (anchor_ref, str_val)])
        structured_tables: list[tuple[str, list[dict[int, tuple[str, str]]]]] = []

        if suffix == ".xlsx":
            with zipfile.ZipFile(path, "r") as zf:
                shared_strings: list[str] = []
                if "xl/sharedStrings.xml" in zf.namelist():
                    sst_root = safe_xml_fromstring(safe_zip_read(zf, "xl/sharedStrings.xml"))
                    for si in sst_root:
                        if _xml_local_tag(si) == "si":
                            shared_strings.append(
                                "".join(
                                    el.text or "" for el in si.iter() if _xml_local_tag(el) == "t"
                                )
                            )
                wb_root = safe_xml_fromstring(safe_zip_read(zf, "xl/workbook.xml"))
                rels_root = safe_xml_fromstring(safe_zip_read(zf, "xl/_rels/workbook.xml.rels"))
                rid_to_target = {
                    rel.attrib["Id"]: normalize_ooxml_member_path(rel.attrib["Target"])
                    for rel in rels_root
                    if "Id" in rel.attrib and "Target" in rel.attrib
                }
                for el in wb_root.iter():
                    if _xml_local_tag(el) != "sheet":
                        continue
                    sh_name = el.attrib.get("name", "")
                    rid = next(
                        (v for k, v in el.attrib.items() if k.endswith("}id") or k == "id"),
                        "",
                    )
                    target = rid_to_target.get(rid, "")
                    if not (sh_name and target and target in zf.namelist()):
                        continue
                    sheet_root = safe_xml_fromstring(safe_zip_read(zf, target))
                    sheet_rows: list[dict[int, tuple[str, str]]] = []
                    for row_el in sheet_root.iter():
                        if _xml_local_tag(row_el) != "row":
                            continue
                        rcells: dict[int, tuple[str, str]] = {}
                        for cell in row_el:
                            if _xml_local_tag(cell) != "c":
                                continue
                            ref = cell.attrib.get("r", "")
                            col_letters = "".join(ch for ch in ref if ch.isalpha())
                            if not col_letters:
                                continue
                            c_idx = _col_letters_to_index(col_letters)
                            c_type = cell.attrib.get("t", "")
                            v_el = next((x for x in cell if _xml_local_tag(x) == "v"), None)
                            if c_type == "s" and v_el is not None and v_el.text is not None:
                                val = shared_strings[int(v_el.text)].strip()
                            elif c_type == "inlineStr":
                                val = "".join(
                                    x.text or "" for x in cell.iter() if _xml_local_tag(x) == "t"
                                ).strip()
                            elif v_el is not None and v_el.text is not None:
                                val = v_el.text.strip()
                            else:
                                val = ""
                            rcells[c_idx] = (f"{sh_name}!{ref}", val)
                        if rcells:
                            sheet_rows.append(rcells)
                    if sheet_rows:
                        structured_tables.append((sh_name, sheet_rows))
        else:
            text = raw_bytes.decode("utf-8-sig", errors="replace")
            csv_rows_raw = list(csv.reader(text.splitlines()))
            csv_rows: list[dict[int, tuple[str, str]]] = []
            for r_num, row_vals in enumerate(csv_rows_raw, start=1):
                rcells = {
                    c_idx: (f"row {r_num}, col {c_idx + 1}", val.strip())
                    for c_idx, val in enumerate(row_vals)
                    if val.strip()
                }
                if rcells:
                    csv_rows.append(rcells)
            if csv_rows:
                structured_tables.append(("csv", csv_rows))

        parsed_rows: list[tuple[str, str | None, str, int, str, float, int | None, str]] = []
        for tbl_name, rows in structured_tables:
            col_country: int | None = None
            col_iso: int | None = None
            col_year: int | None = None
            col_rank: int | None = None
            ind_cols: dict[int, str] = {}

            sheet_yr_match = re.search(r"(20\d{2})", tbl_name)
            sheet_default_yr = int(sheet_yr_match.group(1)) if sheet_yr_match else vintage_year

            for rcells in rows:
                if col_country is None and col_iso is None:
                    low_vals = {i: v.lower() for i, (_, v) in rcells.items()}
                    has_country = any(
                        k in v for v in low_vals.values() for k in ("country", "jurisdiction")
                    )
                    has_ind = any(
                        _match_basel_header_to_indicator(v) is not None for (_, v) in rcells.values()
                    )
                    if has_country and has_ind:
                        for idx, (_, raw_h) in rcells.items():
                            hl = raw_h.lower().strip()
                            if hl in {"iso", "iso2", "iso3", "country code", "code"}:
                                col_iso = idx
                            elif "country" in hl or "jurisdiction" in hl:
                                col_country = idx
                            elif hl in {"year", "edition", "vintage"}:
                                col_year = idx
                            elif hl in {"rank", "ranking"}:
                                col_rank = idx
                            else:
                                matched_ind = _match_basel_header_to_indicator(raw_h)
                                if matched_ind is not None:
                                    ind_cols[idx] = matched_ind
                    continue

                raw_c = rcells.get(col_country, ("", ""))[1] if col_country is not None else ""
                raw_iso = rcells.get(col_iso, ("", ""))[1] if col_iso is not None else ""
                if not raw_c and not raw_iso:
                    continue

                resolved: tuple[str, str, str | None] | None = None
                for tok in (raw_iso, raw_c):
                    if not tok:
                        continue
                    iso_guess = resolve_country_label_to_iso(tok) or tok
                    try:
                        resolved = resolve_jurisdiction_codes(iso_guess)
                        break
                    except ValueError:
                        continue
                if resolved is None:
                    continue
                _, iso2, iso3 = resolved

                yr_val = sheet_default_yr
                if col_year is not None and col_year in rcells:
                    raw_yr = rcells[col_year][1]
                    ym = re.search(r"(20\d{2})", raw_yr)
                    if ym:
                        yr_val = int(ym.group(1))
                if yr_val is None:
                    raise ValueError(
                        "Basel AML tabular file has no year/edition column; pass --basel-aml-year / vintage_year."
                    )

                rk_val: int | None = None
                if col_rank is not None and col_rank in rcells:
                    try:
                        rk_val = int(float(rcells[col_rank][1]))
                    except ValueError:
                        rk_val = None

                for c_idx, ind_id in ind_cols.items():
                    if c_idx not in rcells:
                        continue
                    anchor_ref, raw_num = rcells[c_idx]
                    try:
                        num_val = round(float(raw_num), 4)
                    except ValueError:
                        continue
                    parsed_rows.append(
                        (
                            iso2,
                            iso3,
                            raw_c or iso2,
                            yr_val,
                            ind_id,
                            num_val,
                            rk_val if ind_id == "overall_risk" else None,
                            anchor_ref,
                        )
                    )

        if not parsed_rows:
            raise ValueError(f"No valid Basel AML Index observations parsed from {path}")

        overall_totals_by_yr: dict[int, int] = {}
        for _, _, _, yr_v, ind_id, _, _, _ in parsed_rows:
            if ind_id == "overall_risk":
                overall_totals_by_yr[yr_v] = overall_totals_by_yr.get(yr_v, 0) + 1

        batch: list[tuple] = []
        for iso2, iso3, cname, yr_v, ind_id, num_val, rk_val, anchor in parsed_rows:
            ind_label, ind_cat = BASEL_AML_INDICATORS[ind_id]
            obs_id = f"BASEL-AML:{iso2}:{yr_v}:{ind_id}"
            batch.append(
                (
                    obs_id,
                    "BASEL-AML",
                    iso2,
                    iso3,
                    cname,
                    yr_v,
                    ind_id,
                    ind_label,
                    ind_cat,
                    RiskPolarity.HIGHER_IS_HIGHER_RISK.value,
                    num_val,
                    rk_val,
                    overall_totals_by_yr.get(yr_v) if ind_id == "overall_risk" else None,
                    source_url,
                    sha256,
                    anchor,
                )
            )
        return self.upsert_observations("BASEL-AML", batch)

    def ingest_worldbank_wgi_api(
        self,
        *,
        start_year: int = 2020,
        end_year: int = 2025,
        indicator_codes: Sequence[str] | None = None,
        fetcher: SinglePassFetcher | None = None,
    ) -> int:
        """
        Fetch all 6 Worldwide Governance Indicators (`GOV_WGI_{CC,RL,RQ,GE,PV,VA}.EST`)
        single-pass from World Bank Open Data REST v2 (`source=3`) and reconcile vintages.
        """
        active_fetcher: SinglePassFetcher = fetcher or (
            lambda u: urllib_single_pass_fetch(u, timeout_sec=40)
        )
        codes = tuple(indicator_codes or WB_WGI_INDICATORS.keys())
        total_upserted = 0
        for code in codes:
            url = (
                f"https://api.worldbank.org/v2/country/all/indicator/{code}"
                f"?source=3&format=json&per_page=2500&date={start_year}:{end_year}"
            )
            res = active_fetcher(url)
            if res.status != 200 or not res.body:
                raise RuntimeError(
                    f"World Bank WGI API fetch failed for {code} ({url}): {res.error or res.status}"
                )
            total_upserted += self.ingest_worldbank_wgi_json(
                res.body,
                wb_indicator_code=code,
                source_url=url,
            )
        return total_upserted

    def ingest_generic_tabular_index_csv(
        self,
        csv_path: Path | str,
        index_id: str,
        source_url: str,
        country_column: str,
        vintage_year: int | None = None,
        year_column: str | None = None,
        indicator_columns: Mapping[str, tuple[str, str, RiskPolarity]] | None = None,
        rank_column: str | None = None,
    ) -> int:
        """
        Generic deterministic CSV/TSV ingester for annual/biennial indices
        (`TI-CPI`, `BASEL-AML`, `TJN-FSI`, `TJN-CTHI`, `WB-WGI`).

        `indicator_columns` maps `csv_column_name -> (indicator_id, indicator_category, RiskPolarity)`.
        """
        if vintage_year is None and year_column is None:
            raise ValueError("Provide either a fixed `vintage_year` or a `year_column`.")

        path = Path(csv_path)
        raw_bytes = path.read_bytes()
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

        defn_row = self._conn.execute(
            "SELECT default_polarity FROM index_definitions WHERE index_id = ?",
            (index_id,),
        ).fetchone()
        if defn_row is None:
            raise ValueError(f"Unknown index_id '{index_id}'; register IndexDefinition first.")
        default_pol = RiskPolarity(defn_row["default_polarity"])

        text = raw_bytes.decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(text.splitlines())
        rows = list(reader)

        batch: list[tuple] = []
        for row_num, row in enumerate(rows, start=2):
            raw_country = (row.get(country_column) or "").strip()
            if not raw_country:
                continue
            iso2, _, iso3 = resolve_jurisdiction_codes(raw_country)
            yr = int(row[year_column].strip()) if year_column else int(vintage_year)  # type: ignore[arg-type]
            rank_val = (
                int(row[rank_column].strip())
                if rank_column and (row.get(rank_column) or "").strip().isdigit()
                else None
            )

            cols_map = indicator_columns or {
                k: (normalize_indicator_slug(k), "COMPOSITE", default_pol)
                for k in (reader.fieldnames or [])
                if k not in {country_column, year_column, rank_column}
            }

            for col_name, (ind_id, cat, pol) in cols_map.items():
                raw_val = (row.get(col_name) or "").strip()
                if not raw_val:
                    continue
                try:
                    num_val = round(float(raw_val), 4)
                except ValueError:
                    continue
                obs_id = f"{index_id}:{iso2}:{yr}:{ind_id}"
                batch.append(
                    (
                        obs_id,
                        index_id,
                        iso2,
                        iso3,
                        raw_country,
                        yr,
                        ind_id,
                        col_name,
                        cat,
                        pol.value,
                        num_val,
                        rank_val,
                        None,
                        source_url,
                        sha256,
                        f"row {row_num}, col '{col_name}'",
                    )
                )

        return self.upsert_observations(index_id, batch)

    def query_active_observations(
        self,
        jurisdiction_code_or_name: str,
        index_ids: Sequence[str] | None = None,
        indicator_ids: Sequence[str] | None = None,
        min_year: int | None = None,
    ) -> list[IndexObservationRecord]:
        """Return latest (`is_superseded = 0`) cell-anchored scores for a jurisdiction."""
        _, parent_iso2, _ = resolve_jurisdiction_codes(jurisdiction_code_or_name)
        clauses = ["o.jurisdiction_iso2 = ?", "o.is_superseded = 0"]
        params: list[object] = [parent_iso2]

        if min_year is not None:
            clauses.append("o.vintage_year >= ?")
            params.append(min_year)
        if index_ids:
            ph = ",".join("?" for _ in index_ids)
            clauses.append(f"o.index_id IN ({ph})")
            params.extend(index_ids)
        if indicator_ids:
            ph = ",".join("?" for _ in indicator_ids)
            clauses.append(f"o.indicator_id IN ({ph})")
            params.extend(indicator_ids)

        sql = f"""
            SELECT o.*, d.scale_min, d.scale_max
            FROM index_observations o
            JOIN index_definitions d ON d.index_id = o.index_id
            WHERE {' AND '.join(clauses)}
            ORDER BY o.index_id ASC, o.indicator_category ASC, o.indicator_id ASC
            """  # nosec B608 - static '?' clauses only; values bound via params
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_record(r) for r in rows]

    def get_indicator_trajectory(
        self,
        jurisdiction_code_or_name: str,
        index_id: str,
        indicator_id: str,
    ) -> tuple[IndexObservationRecord, ...]:
        """Return full multi-vintage chronological series (`2021 -> 2023 -> 2025`) for an indicator."""
        _, parent_iso2, _ = resolve_jurisdiction_codes(jurisdiction_code_or_name)
        rows = self._conn.execute(
            """
            SELECT o.*, d.scale_min, d.scale_max
            FROM index_observations o
            JOIN index_definitions d ON d.index_id = o.index_id
            WHERE o.jurisdiction_iso2 = ? AND o.index_id = ? AND o.indicator_id = ?
            ORDER BY o.vintage_year ASC
            """,
            (parent_iso2, index_id, indicator_id),
        ).fetchall()
        return tuple(self._row_to_record(r) for r in rows)

    @staticmethod
    def _row_to_record(r: sqlite3.Row) -> IndexObservationRecord:
        return IndexObservationRecord(
            observation_id=r["observation_id"],
            index_id=r["index_id"],
            jurisdiction_iso2=r["jurisdiction_iso2"],
            jurisdiction_iso3=r["jurisdiction_iso3"],
            country_label_raw=r["country_label_raw"],
            vintage_year=int(r["vintage_year"]),
            indicator_id=r["indicator_id"],
            indicator_label=r["indicator_label"],
            indicator_category=r["indicator_category"],
            polarity=RiskPolarity(r["polarity"]),
            numeric_value=float(r["numeric_value"]),
            scale_min=float(r["scale_min"]),
            scale_max=float(r["scale_max"]),
            source_url=r["source_url"],
            source_sha256=r["source_sha256"],
            cell_anchor=r["cell_anchor"],
            rank_position=int(r["rank_position"]) if r["rank_position"] is not None else None,
            rank_total_countries=(
                int(r["rank_total_countries"]) if r["rank_total_countries"] is not None else None
            ),
            supersedes_observation_id=r["supersedes_observation_id"],
            is_superseded=bool(r["is_superseded"]),
        )
