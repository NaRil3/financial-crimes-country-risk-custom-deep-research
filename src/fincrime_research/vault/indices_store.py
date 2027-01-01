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
import re
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from fincrime_research.ledger.iso_matcher import resolve_jurisdiction_codes
from fincrime_research.ledger.ocindex import OCINDEX_BULK_XLSX_URL
from fincrime_research.security import (
    normalize_ooxml_member_path,
    safe_xml_fromstring,
    safe_zip_read,
)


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
