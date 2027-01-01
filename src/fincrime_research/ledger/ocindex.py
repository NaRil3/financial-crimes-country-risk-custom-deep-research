"""
Deterministic GI-TOC Organized Crime Index (`ocindex.net`) inventory builder.

Derived from Chromium inspection of `https://ocindex.net` (193 UN member states across
vintages 2021, 2023, and 2025):
  - Official bulk workbook: `https://ocindex.net/assets/downloads/global_oc_index.xlsx`
  - Country profile SPA route: `https://ocindex.net/country/<web_slug>`
  - Country profile PDF (2025): `https://ocindex.net/assets/downloads/2025/english/ocindex_profile_<pdf_slug>_2025.pdf`
  - Global report PDFs (2021, 2023, 2025): `https://ocindex.net/assets/downloads/<year>/english/global-ocindex-report.pdf`

Parses `.xlsx` files using Python's standard library (`zipfile` + `xml.etree.ElementTree`)
with zero third-party runtime dependencies (`LD-007`).
"""

from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from fincrime_research.ledger.iso_matcher import SLUG_TO_ISO
from fincrime_research.ledger.store import AuthorityLedgerStore
from fincrime_research.models import CatalogUrlEntry
from fincrime_research.security import (
    normalize_ooxml_member_path,
    safe_xml_fromstring,
    safe_zip_read,
)

OCINDEX_BULK_XLSX_URL = "https://ocindex.net/assets/downloads/global_oc_index.xlsx"
OCINDEX_VINTAGES: tuple[int, ...] = (2021, 2023, 2025)


def _fold_ascii(text: str) -> str:
    """Fold accented Latin characters (e.g., 'Côte', 'Türkiye') to lowercase ASCII."""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    # Explicit fallback for non-decomposing ligatures/letters if encountered
    return ascii_only.replace("ß", "ss").lower()


def to_ocindex_web_slug(country_name: str) -> str:
    """
    Convert an official GI-TOC country label to its `ocindex.net/country/<slug>` path slug.

    Rules verified across all 193 `ocindex.net` country links:
      - Fold diacritics to ASCII lowercase (`Türkiye` -> `turkiye`)
      - Strip apostrophes without inserting separators (`Côte d'Ivoire` -> `cote-divoire`)
      - Strip commas, periods, and parentheses; collapse whitespace/hyphens to `-`
        (`Congo, Dem. Rep.` -> `congo-dem-rep`, `St. Lucia` -> `st-lucia`)
    """
    folded = _fold_ascii(country_name)
    no_apostrophes = re.sub(r"['’`]", "", folded)
    cleaned = re.sub(r"[^a-z0-9]+", "-", no_apostrophes).strip("-")
    return cleaned


def to_ocindex_pdf_slug(country_name: str) -> str:
    """
    Convert an official GI-TOC country label to its `ocindex_profile_<pdf_slug>_2025.pdf` token.

    Unlike web slugs, PDF filenames convert apostrophes, hyphens, and spaces into underscores
    (`Côte d'Ivoire` -> `cote_d_ivoire`, `Congo, Dem. Rep.` -> `congo_dem_rep`).
    """
    folded = _fold_ascii(country_name)
    cleaned = re.sub(r"[^a-z0-9]+", "_", folded).strip("_")
    return cleaned


def parse_ocindex_xlsx_countries(xlsx_path: Path | str) -> list[str]:
    """
    Extract ordered unique country names from column C (`Country`) of `2025_dataset`
    (or the first `*_dataset` worksheet) inside `global_oc_index.xlsx` using stdlib XML/ZIP.
    """
    ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"

    with zipfile.ZipFile(xlsx_path, "r") as zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sst_root = safe_xml_fromstring(safe_zip_read(zf, "xl/sharedStrings.xml"))
            for si in sst_root.findall("main:si", ns):
                parts = [t.text or "" for t in si.findall(".//main:t", ns)]
                shared_strings.append("".join(parts))

        wb_root = safe_xml_fromstring(safe_zip_read(zf, "xl/workbook.xml"))
        rels_root = safe_xml_fromstring(safe_zip_read(zf, "xl/_rels/workbook.xml.rels"))
        rid_to_target = {
            rel.attrib["Id"]: normalize_ooxml_member_path(rel.attrib["Target"])
            for rel in rels_root
            if "Id" in rel.attrib and "Target" in rel.attrib
        }

        target_sheet_path: str | None = None
        for sheet in wb_root.findall(".//main:sheet", ns):
            name = sheet.attrib.get("name", "")
            rid = sheet.attrib.get(rel_ns, "")
            target = rid_to_target.get(rid, "")
            if not target:
                continue
            if name == "2025_dataset":
                target_sheet_path = target
                break
            if target_sheet_path is None and name.endswith("_dataset"):
                target_sheet_path = target

        if target_sheet_path is None or target_sheet_path not in zf.namelist():
            raise ValueError("No '*_dataset' worksheet found in OC Index workbook.")

        sheet_root = safe_xml_fromstring(safe_zip_read(zf, target_sheet_path))
        countries: list[str] = []
        seen: set[str] = set()

        for row in sheet_root.findall(".//main:sheetData/main:row", ns):
            if row.attrib.get("r") == "1":
                continue  # Header row
            for cell in row.findall("main:c", ns):
                ref = cell.attrib.get("r", "")
                col_letters = "".join(ch for ch in ref if ch.isalpha())
                if col_letters != "C":
                    continue
                cell_type = cell.attrib.get("t", "")
                v_elem = cell.find("main:v", ns)
                if cell_type == "s" and v_elem is not None and v_elem.text is not None:
                    val = shared_strings[int(v_elem.text)].strip()
                elif cell_type == "inlineStr":
                    val = "".join(t.text or "" for t in cell.findall(".//main:t", ns)).strip()
                elif v_elem is not None and v_elem.text is not None:
                    val = v_elem.text.strip()
                else:
                    val = ""

                if val and val not in seen:
                    seen.add(val)
                    countries.append(val)
        return countries


def build_ocindex_catalog_entries(
    countries: list[str],
    latest_profile_year: int = 2025,
) -> list[CatalogUrlEntry]:
    """Build deterministic `CatalogUrlEntry` records for `GITOC-OCI` (`ocindex.net`)."""
    entries: list[CatalogUrlEntry] = [
        CatalogUrlEntry(
            url=OCINDEX_BULK_XLSX_URL,
            source_id="GITOC-OCI",
            primary_iso=None,
            jurisdictions=(),
            detected_year=latest_profile_year,
            lastmod=None,
            content_type="TABULAR",
        )
    ]

    for vintage in OCINDEX_VINTAGES:
        entries.append(
            CatalogUrlEntry(
                url=f"https://ocindex.net/assets/downloads/{vintage}/english/global-ocindex-report.pdf",
                source_id="GITOC-OCI",
                primary_iso=None,
                jurisdictions=(),
                detected_year=vintage,
                lastmod=None,
                content_type="PDF",
            )
        )

    for name in countries:
        web_slug = to_ocindex_web_slug(name)
        pdf_slug = to_ocindex_pdf_slug(name)
        iso = SLUG_TO_ISO.get(web_slug)
        isos = (iso,) if iso else ()

        entries.append(
            CatalogUrlEntry(
                url=f"https://ocindex.net/country/{web_slug}",
                source_id="GITOC-OCI",
                primary_iso=iso,
                jurisdictions=isos,
                detected_year=latest_profile_year,
                lastmod=None,
                content_type="HTML",
            )
        )
        entries.append(
            CatalogUrlEntry(
                url=(
                    f"https://ocindex.net/assets/downloads/{latest_profile_year}/english/"
                    f"ocindex_profile_{pdf_slug}_{latest_profile_year}.pdf"
                ),
                source_id="GITOC-OCI",
                primary_iso=iso,
                jurisdictions=isos,
                detected_year=latest_profile_year,
                lastmod=None,
                content_type="PDF",
            )
        )

    return entries


def register_ocindex_inventory_in_store(
    store: AuthorityLedgerStore,
    countries: list[str],
    latest_profile_year: int = 2025,
) -> int:
    """
    Insert all `GITOC-OCI` URLs into `ledger_url_catalog` and mark `ocindex.net`
    resolved in `manual_inventory_queue`.
    """
    entries = build_ocindex_catalog_entries(countries, latest_profile_year=latest_profile_year)
    inserted = store.upsert_catalog_urls(entries)
    with store._conn:
        store._conn.execute(
            """
            UPDATE manual_inventory_queue
            SET resolved = 1
            WHERE source_id = 'GITOC-OCI' AND domain = 'ocindex.net'
            """
        )
    return inserted
