"""
Read-only Tier-0 FATF Vault Bridge & Step-0 Pre-Flight Ground-Truth Resolver (`UD-006`, `UD-013`).

Connects `AuthorityLedgerStore` (ISO-2 keyed Egmont FIUs, BIS Central Banks, and Sitemap/OC-Index
URL catalog) with `fatf_rag.db` (ISO-3 keyed `ratings_truth`, `ratings_history`,
`corpus_sync_audit`, and 119.7k MER/FUR `chunks`).

Enforces critical deterministic invariants:
  - Read-only SQLite URI (`?mode=ro`) on external `fatf_rag.db` files.
  - Per-jurisdiction latest-round scoping (`MAX(methodology_year)` — `C-06`) so 14 dual-round
    jurisdictions (`2013` + `2022`) never leak stale 4th-round chunks on current-state queries.
  - Surgical graph packet stitching (`[primary chunks] + [next_chunk_id] + [conclusion_chunk_id]`)
    and `supersedes_chunk_id` lineage walking (`D-05`, `C-02`).
  - `corpus_sync_audit` delta routing so live web searches on FATF/FSRB domains only fire when
    `sync_status != 'IN_SYNC'` or for post-table plenaries.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from fincrime_research.ledger.iso_matcher import SLUG_TO_ISO, resolve_jurisdiction_codes
from fincrime_research.ledger.store import AuthorityLedgerStore
from fincrime_research.models import (
    CatalogUrlEntry,
    CountryAuthorityRecord,
    CountryAuthorityRole,
)
from fincrime_research.vault.indices_store import IndexObservationRecord, IndicesVaultStore


_ISO_FALLBACK_DISPLAY_NAMES: dict[str, str] = {}
for _slug, _iso in sorted(SLUG_TO_ISO.items(), key=lambda kv: len(kv[0])):
    if _iso not in _ISO_FALLBACK_DISPLAY_NAMES and len(_slug) >= 4:
        _ISO_FALLBACK_DISPLAY_NAMES[_iso] = _slug.replace("-", " ").title()


def _metric_sort_key(metric_id: str) -> tuple[int, int]:
    """Order `IO.1..IO.11` first, followed by `R.1..R.40`."""
    upper = metric_id.upper().strip()
    m = re.match(r"^(IO|R)\.?(\d+)$", upper)
    if not m:
        return (9, 999)
    prefix, num = m.group(1), int(m.group(2))
    return (0 if prefix == "IO" else 1, num)


def normalize_fatf_metric_id(raw_metric: str) -> str:
    """Normalize `'r10'`, `'R.10'`, `'io6'`, `'IO.6'` -> canonical `'R.10'` / `'IO.6'`."""
    cleaned = raw_metric.upper().strip().replace(" ", "")
    m = re.fullmatch(r"(IO|R)\.?(\d{1,2})", cleaned)
    if not m:
        raise ValueError(f"Invalid FATF metric identifier: '{raw_metric}'")
    prefix, num = m.group(1), int(m.group(2))
    if prefix == "IO" and not (1 <= num <= 11):
        raise ValueError(f"Immediate Outcome out of range (1..11): '{raw_metric}'")
    if prefix == "R" and not (1 <= num <= 40):
        raise ValueError(f"Recommendation out of range (1..40): '{raw_metric}'")
    return f"{prefix}.{num}"


@dataclass(frozen=True)
class FatfMetricTruth:
    """Deterministic rating truth + corpus sync status for one `(ISO-3, metric_id)`."""

    jurisdiction_iso3: str
    jurisdiction_name: str
    assessing_body: str
    methodology_year: int
    metric_id: str
    metric_type: str
    current_rating: str
    baseline_report_date: str
    last_updated_report_type: str
    last_updated_date: str
    sync_status: str
    latest_pdf_doc_id: str | None = None
    latest_pdf_date: str | None = None


@dataclass(frozen=True)
class FatfHistoryStep:
    """Single chronological evaluation snapshot (`MER -> FUR -> FUAR`) from `ratings_history`."""

    report_seq: int
    report_type: str
    report_date: str
    assessing_body: str
    metric_id: str
    rating: str
    report_url: str | None


@dataclass(frozen=True)
class FatfChunkEvidence:
    """Verbatim chunk record with deterministic `EV-FATF-<chunk_id>` Evidence ID."""

    chunk_id: str
    doc_id: str
    jurisdiction_iso3: str
    assessing_body: str
    report_type: str
    methodology_year: int
    publication_date: str
    section_category: str
    primary_metric: str
    sub_criterion: str | None
    page_start: int
    page_end: int
    micro_header: str
    raw_body: str
    is_conclusion_anchor: bool = False
    is_neighbor_expansion: bool = False
    superseded_lineage_ids: tuple[str, ...] = ()

    @property
    def evidence_id(self) -> str:
        return f"EV-FATF-{self.chunk_id}"


@dataclass(frozen=True)
class FatfStitchedPacket:
    """Zero-drift context packet pairing deterministic rating truth with stitched verbatim chunks."""

    metric_id: str
    truth: FatfMetricTruth | None
    trajectory: tuple[FatfHistoryStep, ...]
    chunks: tuple[FatfChunkEvidence, ...]
    requires_live_web_delta: bool


@dataclass(frozen=True)
class CountryPreflightDossier:
    """
    Step-0 deterministic Ground-Truth Dossier joining `AuthorityLedgerStore` + `fatf_rag.db` (`UD-013`).
    Constructed in `<10 ms` with zero LLM calls.
    """

    requested_code: str
    canonical_iso2: str
    parent_iso2: str
    iso3: str | None
    jurisdiction_name: str | None
    assessing_body: str | None
    active_methodology_year: int | None
    available_methodology_years: tuple[int, ...]
    fatf_high_water_mark_date: str | None
    ratings_by_metric: dict[str, FatfMetricTruth]
    metrics_requiring_web_delta: tuple[str, ...]
    domestic_fius: tuple[CountryAuthorityRecord, ...]
    domestic_central_banks: tuple[CountryAuthorityRecord, ...]
    catalog_leads: tuple[CatalogUrlEntry, ...]
    active_index_observations: tuple[IndexObservationRecord, ...] = ()


class FatfVaultClient:
    """Read-only SQLite connector to `fatf_rag.db`."""

    def __init__(
        self,
        db_path_or_conn: Path | str | sqlite3.Connection,
        read_only: bool = True,
    ) -> None:
        if isinstance(db_path_or_conn, sqlite3.Connection):
            self._conn = db_path_or_conn
            self._owns_conn = False
        else:
            path = Path(db_path_or_conn)
            if not path.is_file():
                raise FileNotFoundError(f"FATF Vault SQLite database not found: {path}")
            if read_only:
                uri = f"file:{path.resolve().as_posix()}?mode=ro"
                self._conn = sqlite3.connect(uri, uri=True)
            else:
                self._conn = sqlite3.connect(str(path))
            self._owns_conn = True
        self._conn.row_factory = sqlite3.Row

    def close(self) -> None:
        if self._owns_conn:
            self._conn.close()

    def __enter__(self) -> FatfVaultClient:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def list_methodology_years(self, iso3: str) -> tuple[int, ...]:
        rows = self._conn.execute(
            """
            SELECT DISTINCT methodology_year
            FROM ratings_truth
            WHERE jurisdiction_iso = ?
            ORDER BY methodology_year ASC
            """,
            (iso3.upper(),),
        ).fetchall()
        return tuple(int(r["methodology_year"]) for r in rows)

    def resolve_active_methodology_year(self, iso3: str) -> int | None:
        """
        Enforce `C-06`: select `MAX(methodology_year)` so dual-round jurisdictions (`2013` + `2022`)
        resolve current-state slots strictly against their latest active evaluation round.
        """
        years = self.list_methodology_years(iso3)
        return years[-1] if years else None

    def get_jurisdiction_ratings_truth(
        self,
        iso3: str,
        methodology_year: int | None = None,
    ) -> dict[str, FatfMetricTruth]:
        target_iso3 = iso3.upper()
        active_year = (
            methodology_year
            if methodology_year is not None
            else self.resolve_active_methodology_year(target_iso3)
        )
        if active_year is None:
            return {}

        rows = self._conn.execute(
            """
            SELECT
                t.jurisdiction_iso,
                t.jurisdiction_name,
                t.assessing_body,
                t.methodology_year,
                t.metric_id,
                t.metric_type,
                t.current_rating,
                t.baseline_report_date,
                t.last_updated_report_type,
                t.last_updated_date,
                COALESCE(a.sync_status, 'IN_SYNC') AS sync_status,
                a.latest_pdf_doc_id,
                a.latest_pdf_date
            FROM ratings_truth t
            LEFT JOIN corpus_sync_audit a
                ON a.jurisdiction_iso = t.jurisdiction_iso
               AND a.methodology_year = t.methodology_year
               AND a.metric_id = t.metric_id
            WHERE t.jurisdiction_iso = ? AND t.methodology_year = ?
            """,
            (target_iso3, active_year),
        ).fetchall()

        ordered = sorted(rows, key=lambda r: _metric_sort_key(r["metric_id"]))
        return {
            r["metric_id"]: FatfMetricTruth(
                jurisdiction_iso3=r["jurisdiction_iso"],
                jurisdiction_name=r["jurisdiction_name"],
                assessing_body=r["assessing_body"],
                methodology_year=int(r["methodology_year"]),
                metric_id=r["metric_id"],
                metric_type=r["metric_type"],
                current_rating=r["current_rating"],
                baseline_report_date=r["baseline_report_date"],
                last_updated_report_type=r["last_updated_report_type"],
                last_updated_date=r["last_updated_date"],
                sync_status=r["sync_status"],
                latest_pdf_doc_id=r["latest_pdf_doc_id"],
                latest_pdf_date=r["latest_pdf_date"],
            )
            for r in ordered
        }

    def get_metric_trajectory(
        self,
        iso3: str,
        metric_id: str,
        methodology_year: int | None = None,
    ) -> tuple[FatfHistoryStep, ...]:
        target_iso3 = iso3.upper()
        canon_metric = normalize_fatf_metric_id(metric_id)
        active_year = (
            methodology_year
            if methodology_year is not None
            else self.resolve_active_methodology_year(target_iso3)
        )
        if active_year is None:
            return ()

        rows = self._conn.execute(
            """
            SELECT report_seq, report_type, report_date, assessing_body, metric_id, rating, report_url
            FROM ratings_history
            WHERE jurisdiction_iso = ? AND methodology_year = ? AND metric_id = ?
            ORDER BY report_seq ASC
            """,
            (target_iso3, active_year, canon_metric),
        ).fetchall()
        return tuple(
            FatfHistoryStep(
                report_seq=int(r["report_seq"]),
                report_type=r["report_type"],
                report_date=r["report_date"],
                assessing_body=r["assessing_body"],
                metric_id=r["metric_id"],
                rating=r["rating"],
                report_url=r["report_url"],
            )
            for r in rows
        )

    def _walk_supersedes_lineage(self, start_supersedes_id: str | None, max_hops: int = 6) -> tuple[str, ...]:
        lineage: list[str] = []
        curr = start_supersedes_id
        hops = 0
        while curr and hops < max_hops:
            lineage.append(curr)
            row = self._conn.execute(
                "SELECT supersedes_chunk_id FROM chunks WHERE chunk_id = ?",
                (curr,),
            ).fetchone()
            curr = row["supersedes_chunk_id"] if row else None
            hops += 1
        return tuple(lineage)

    def _row_to_chunk_evidence(
        self,
        row: sqlite3.Row,
        is_conclusion: bool = False,
        is_neighbor: bool = False,
    ) -> FatfChunkEvidence:
        lineage = self._walk_supersedes_lineage(row["supersedes_chunk_id"])
        return FatfChunkEvidence(
            chunk_id=row["chunk_id"],
            doc_id=row["doc_id"],
            jurisdiction_iso3=row["jurisdiction_iso"],
            assessing_body=row["assessing_body"],
            report_type=row["report_type"],
            methodology_year=int(row["methodology_year"]),
            publication_date=row["publication_date"],
            section_category=row["section_category"],
            primary_metric=row["primary_metric"],
            sub_criterion=row["sub_criterion"],
            page_start=int(row["page_start"]),
            page_end=int(row["page_end"]),
            micro_header=row["micro_header"],
            raw_body=row["raw_body"],
            is_conclusion_anchor=is_conclusion,
            is_neighbor_expansion=is_neighbor,
            superseded_lineage_ids=lineage,
        )

    def fetch_stitched_evidence_packet(
        self,
        iso3: str,
        metric_id: str,
        sub_criterion_filter: str | None = None,
        fts_query: str | None = None,
        methodology_year: int | None = None,
        max_primary_chunks: int = 4,
    ) -> FatfStitchedPacket:
        """
        Assemble a deterministic stitched packet (`D-05`, `C-01`, `C-02`):
          1. Active (`is_superseded = 0`) primary chunks scoped to `active_methodology_year` (`C-06`).
          2. Immediate `next_chunk_id` neighbor expansion for multi-chunk criteria/tables.
          3. Guaranteed `conclusion_chunk_id` anchor injection (`Weighting and Conclusion`).
          4. Full `supersedes_chunk_id` backward lineage for audit tables.
        """
        target_iso3 = iso3.upper()
        canon_metric = normalize_fatf_metric_id(metric_id)
        active_year = (
            methodology_year
            if methodology_year is not None
            else self.resolve_active_methodology_year(target_iso3)
        )

        truth_map = (
            self.get_jurisdiction_ratings_truth(target_iso3, methodology_year=active_year)
            if active_year is not None
            else {}
        )
        truth = truth_map.get(canon_metric)
        trajectory = (
            self.get_metric_trajectory(target_iso3, canon_metric, methodology_year=active_year)
            if active_year is not None
            else ()
        )

        if active_year is None:
            return FatfStitchedPacket(
                metric_id=canon_metric,
                truth=None,
                trajectory=(),
                chunks=(),
                requires_live_web_delta=True,
            )

        params: list[object] = [target_iso3, canon_metric, active_year]
        extra_sql = ""
        join_sql = ""

        if sub_criterion_filter:
            extra_sql += " AND c.sub_criterion LIKE ?"
            params.append(f"%{sub_criterion_filter}%")

        if fts_query:
            join_sql = "JOIN chunks_fts f ON f.rowid = c.rowid"
            extra_sql += " AND chunks_fts MATCH ?"
            params.append(fts_query)
            order_sql = "ORDER BY bm25(chunks_fts) ASC, c.publication_date DESC"
        else:
            order_sql = "ORDER BY c.publication_date DESC, c.page_start ASC, c.chunk_id ASC"

        params.append(max_primary_chunks)
        sql = f"""
            SELECT c.*
            FROM chunks c
            {join_sql}
            WHERE c.jurisdiction_iso = ?
              AND c.primary_metric = ?
              AND c.methodology_year = ?
              AND c.is_superseded = 0
              {extra_sql}
            {order_sql}
            LIMIT ?
            """  # nosec B608 - static SQL clauses only; values bound via params
        primary_rows = self._conn.execute(sql, params).fetchall()

        stitched: list[FatfChunkEvidence] = []
        seen_ids: set[str] = set()
        conclusion_ids_to_append: list[str] = []

        for row in primary_rows:
            cid = row["chunk_id"]
            if cid not in seen_ids:
                seen_ids.add(cid)
                stitched.append(self._row_to_chunk_evidence(row))

            next_id = row["next_chunk_id"]
            if next_id and next_id not in seen_ids:
                next_row = self._conn.execute(
                    "SELECT * FROM chunks WHERE chunk_id = ? AND is_superseded = 0",
                    (next_id,),
                ).fetchone()
                if next_row is not None:
                    seen_ids.add(next_id)
                    stitched.append(self._row_to_chunk_evidence(next_row, is_neighbor=True))

            conc_id = row["conclusion_chunk_id"]
            if conc_id and conc_id not in seen_ids and conc_id not in conclusion_ids_to_append:
                conclusion_ids_to_append.append(conc_id)

        # C-02 fallback: if primary rows lacked conclusion_chunk_id pointer, check for an active
        # Weighting / Conclusion chunk directly on the metric.
        if not conclusion_ids_to_append:
            direct_conc = self._conn.execute(
                """
                SELECT chunk_id FROM chunks
                WHERE jurisdiction_iso = ?
                  AND primary_metric = ?
                  AND methodology_year = ?
                  AND is_superseded = 0
                  AND (sub_criterion LIKE '%Conclusion%' OR sub_criterion LIKE '%Weighting%')
                ORDER BY publication_date DESC
                LIMIT 1
                """,
                (target_iso3, canon_metric, active_year),
            ).fetchone()
            if direct_conc and direct_conc["chunk_id"] not in seen_ids:
                conclusion_ids_to_append.append(direct_conc["chunk_id"])

        for conc_id in conclusion_ids_to_append:
            if conc_id in seen_ids:
                continue
            conc_row = self._conn.execute(
                "SELECT * FROM chunks WHERE chunk_id = ?",
                (conc_id,),
            ).fetchone()
            if conc_row is not None:
                seen_ids.add(conc_id)
                stitched.append(self._row_to_chunk_evidence(conc_row, is_conclusion=True))

        needs_delta = (truth is None) or (truth.sync_status != "IN_SYNC") or (len(stitched) == 0)
        return FatfStitchedPacket(
            metric_id=canon_metric,
            truth=truth,
            trajectory=trajectory,
            chunks=tuple(stitched),
            requires_live_web_delta=needs_delta,
        )


class PreflightTruthResolver:
    """
    Step-0 deterministic compiler joining `AuthorityLedgerStore`, `FatfVaultClient`,
    and `IndicesVaultStore` (`UD-013`, `UD-014`).
    """

    def __init__(
        self,
        ledger_store: AuthorityLedgerStore,
        fatf_vault: FatfVaultClient | None = None,
        indices_vault: IndicesVaultStore | None = None,
    ) -> None:
        self.ledger_store = ledger_store
        self.fatf_vault = fatf_vault
        self.indices_vault = indices_vault

    def build_country_dossier(
        self,
        jurisdiction_code_or_name: str,
        min_pub_date: str | None = None,
        methodology_year: int | None = None,
    ) -> CountryPreflightDossier:
        """
        Compile the complete deterministic ground-truth posture for a jurisdiction in `<10 ms`.
        """
        canonical_iso2, parent_iso2, iso3 = resolve_jurisdiction_codes(jurisdiction_code_or_name)

        min_year: int | None = None
        if min_pub_date:
            m = re.match(r"^(\d{4})", min_pub_date.strip())
            if m:
                min_year = int(m.group(1))

        # Domestic authorities: match exact ISO-2/3166-2 first, falling back to parent sovereign state
        fius = self.ledger_store.query_country_authorities(
            canonical_iso2, role=CountryAuthorityRole.NATIONAL_FIU
        )
        if not fius and parent_iso2 != canonical_iso2:
            fius = self.ledger_store.query_country_authorities(
                parent_iso2, role=CountryAuthorityRole.NATIONAL_FIU
            )

        cbanks = self.ledger_store.query_country_authorities(
            canonical_iso2, role=CountryAuthorityRole.CENTRAL_BANK
        )
        if not cbanks and parent_iso2 != canonical_iso2:
            cbanks = self.ledger_store.query_country_authorities(
                parent_iso2, role=CountryAuthorityRole.CENTRAL_BANK
            )

        # Pre-indexed URL catalog leads (union of subdivision + parent state if subdivision requested)
        leads = list(
            self.ledger_store.query_catalog_urls(
                jurisdiction_iso=canonical_iso2, min_year=min_year
            )
        )
        if parent_iso2 != canonical_iso2:
            seen_urls = {e.url for e in leads}
            for p_entry in self.ledger_store.query_catalog_urls(
                jurisdiction_iso=parent_iso2, min_year=min_year
            ):
                if p_entry.url not in seen_urls:
                    leads.append(p_entry)

        avail_years: tuple[int, ...] = ()
        active_year: int | None = None
        ratings_map: dict[str, FatfMetricTruth] = {}
        jur_name: str | None = None
        assessing_body: str | None = None
        high_water_mark: str | None = None
        delta_metrics: tuple[str, ...] = ()

        if self.fatf_vault is not None and iso3 is not None:
            avail_years = self.fatf_vault.list_methodology_years(iso3)
            active_year = (
                methodology_year
                if methodology_year is not None
                else (avail_years[-1] if avail_years else None)
            )
            if active_year is not None:
                ratings_map = self.fatf_vault.get_jurisdiction_ratings_truth(
                    iso3, methodology_year=active_year
                )
                if ratings_map:
                    sample = next(iter(ratings_map.values()))
                    jur_name = sample.jurisdiction_name
                    assessing_body = sample.assessing_body
                    high_water_mark = max(t.last_updated_date for t in ratings_map.values())
                    delta_metrics = tuple(
                        m_id
                        for m_id, t in ratings_map.items()
                        if t.sync_status != "IN_SYNC"
                    )

        index_obs: tuple[IndexObservationRecord, ...] = ()
        if self.indices_vault is not None:
            index_obs = tuple(
                self.indices_vault.query_active_observations(
                    parent_iso2,
                    min_year=min_year,
                )
            )

        if jur_name is None:
            jur_name = _ISO_FALLBACK_DISPLAY_NAMES.get(canonical_iso2) or (
                index_obs[0].country_label_raw if index_obs else None
            )

        return CountryPreflightDossier(
            requested_code=jurisdiction_code_or_name,
            canonical_iso2=canonical_iso2,
            parent_iso2=parent_iso2,
            iso3=iso3,
            jurisdiction_name=jur_name,
            assessing_body=assessing_body,
            active_methodology_year=active_year,
            available_methodology_years=avail_years,
            fatf_high_water_mark_date=high_water_mark,
            ratings_by_metric=ratings_map,
            metrics_requiring_web_delta=delta_metrics,
            domestic_fius=tuple(fius),
            domestic_central_banks=tuple(cbanks),
            catalog_leads=tuple(leads),
            active_index_observations=index_obs,
        )
