"""
Multi-Vintage US Dept. of State INCSR Vault (`incsr_vault.db` — `UD-003`, Milestone M3).

Ingests annual International Narcotics Control Strategy Report (INCSR) Volume I
(Drug and Chemical Control) and Volume II (Money Laundering and Financial Crimes)
PDF or Markdown releases by splitting country chapters deterministically and
maintaining chronological supersession pointers (`is_superseded`, `supersedes_chapter_id`)
mirroring `fatf_rag.db`.

Every chapter carries `JurisdictionLens.US_CENTRIC`, `AuthorityTier.T2_INSTITUTIONAL_INDEX`,
FTS5 BM25 search, and deterministic `EV-INCSR-<chapter_id>` Evidence IDs.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from fincrime_research.ledger.iso_matcher import resolve_country_label_to_iso, resolve_jurisdiction_codes
from fincrime_research.models import AuthorityTier, JurisdictionLens

INCSR_DDL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS incsr_chapters (
    chapter_id TEXT PRIMARY KEY,
    volume TEXT NOT NULL CHECK (volume IN ('VOL1_NARCOTICS', 'VOL2_MONEY_LAUNDERING')),
    vintage_year INTEGER NOT NULL,
    jurisdiction_iso2 TEXT NOT NULL,
    jurisdiction_iso3 TEXT,
    country_heading_raw TEXT NOT NULL,
    source_doc_sha256 TEXT NOT NULL,
    source_url TEXT NOT NULL,
    md_line_start INTEGER NOT NULL,
    md_line_end INTEGER NOT NULL,
    micro_header TEXT NOT NULL,
    raw_body TEXT NOT NULL,
    supersedes_chapter_id TEXT REFERENCES incsr_chapters(chapter_id),
    is_superseded INTEGER NOT NULL DEFAULT 0 CHECK (is_superseded IN (0, 1)),
    UNIQUE (volume, vintage_year, jurisdiction_iso2)
);

CREATE INDEX IF NOT EXISTS idx_incsr_active_lookup
    ON incsr_chapters (jurisdiction_iso2, is_superseded, volume);

CREATE VIRTUAL TABLE IF NOT EXISTS incsr_chapters_fts USING fts5(
    chapter_id UNINDEXED,
    micro_header,
    raw_body,
    content='incsr_chapters',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS incsr_ai AFTER INSERT ON incsr_chapters BEGIN
    INSERT INTO incsr_chapters_fts(rowid, chapter_id, micro_header, raw_body)
    VALUES (new.rowid, new.chapter_id, new.micro_header, new.raw_body);
END;

CREATE TRIGGER IF NOT EXISTS incsr_ad AFTER DELETE ON incsr_chapters BEGIN
    INSERT INTO incsr_chapters_fts(incsr_chapters_fts, rowid, chapter_id, micro_header, raw_body)
    VALUES ('delete', old.rowid, old.chapter_id, old.micro_header, old.raw_body);
END;
"""

_CHAPTER_HEADING_RE = re.compile(r"^(?:#{1,4}\s+|\*\*)([A-Z][A-Za-zÀ-ÿ'’()., -]{2,65}?)(?:\*\*)?\s*$")
_NON_COUNTRY_HEADINGS = frozenset(
    {
        "introduction",
        "executive summary",
        "table of contents",
        "abbreviations",
        "acronyms",
        "common abbreviations",
        "legislative basis",
        "major money laundering countries",
        "country reports",
        "comparative table",
        "methodology",
        "overview",
    }
)


@dataclass(frozen=True)
class IncsrChapterRecord:
    """Single country chapter from an annual INCSR vintage with `EV-INCSR-*` Evidence ID."""

    chapter_id: str
    volume: str
    vintage_year: int
    jurisdiction_iso2: str
    jurisdiction_iso3: str | None
    country_heading_raw: str
    source_doc_sha256: str
    source_url: str
    md_line_start: int
    md_line_end: int
    micro_header: str
    raw_body: str
    supersedes_chapter_id: str | None
    is_superseded: bool

    @property
    def evidence_id(self) -> str:
        return f"EV-INCSR-{self.chapter_id}"

    @property
    def tier(self) -> AuthorityTier:
        return AuthorityTier.T2_INSTITUTIONAL_INDEX

    @property
    def lens(self) -> JurisdictionLens:
        return JurisdictionLens.US_CENTRIC


def split_incsr_markdown_into_country_chapters(
    markdown_text: str,
) -> list[tuple[str, str | None, str, int, int, str]]:
    """
    Deterministically partition an INCSR volume's Markdown into per-country chapters:
    returns `(iso2, iso3, raw_country_heading, line_start, line_end, chapter_body)`.
    """
    lines = markdown_text.splitlines()
    boundaries: list[tuple[int, str, str | None, str]] = []

    for idx0, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        m = _CHAPTER_HEADING_RE.match(stripped)
        if not m:
            continue
        candidate_title = m.group(1).strip()
        if candidate_title.lower() in _NON_COUNTRY_HEADINGS:
            continue
        # Only accept headings whose entire normalized title resolves strictly to a country
        iso = resolve_country_label_to_iso(candidate_title)
        if iso is None:
            continue
        # Guard against long sentence headings that happen to mention a country name
        if len(candidate_title.split()) > 6:
            continue
        _, parent_iso2, iso3 = resolve_jurisdiction_codes(iso)
        boundaries.append((idx0 + 1, parent_iso2, iso3, candidate_title))

    chapters: list[tuple[str, str | None, str, int, int, str]] = []
    seen_isos: set[str] = set()
    for i, (start_ln, iso2, iso3, heading_raw) in enumerate(boundaries):
        end_ln = boundaries[i + 1][0] - 1 if i + 1 < len(boundaries) else len(lines)
        body = "\n".join(lines[start_ln - 1 : end_ln]).strip()
        # Skip short Table-of-Contents entries (< 120 chars) so only actual narrative chapters ingest
        if len(body) < 120 or iso2 in seen_isos:
            continue
        seen_isos.add(iso2)
        chapters.append((iso2, iso3, heading_raw, start_ln, end_ln, body))

    return chapters


class IncsrVintageStore:
    """SQLite store for multi-vintage US State Dept INCSR country chapters (`UD-003`)."""

    def __init__(self, db_path: Path | str = ":memory:", read_only: bool = False) -> None:
        self.db_path = str(db_path)
        if read_only and self.db_path != ":memory:":
            p = Path(self.db_path)
            if not p.is_file():
                raise FileNotFoundError(f"INCSR Vault DB not found: {p}")
            self._conn = sqlite3.connect(f"file:{p.resolve().as_posix()}?mode=ro", uri=True)
        else:
            if self.db_path != ":memory:":
                Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(self.db_path)
            if self.db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL;")
            self._conn.executescript(INCSR_DDL)
        self._conn.row_factory = sqlite3.Row

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> IncsrVintageStore:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _reconcile_supersession(self, volume: str) -> None:
        rows = self._conn.execute(
            """
            SELECT chapter_id, jurisdiction_iso2, vintage_year
            FROM incsr_chapters
            WHERE volume = ?
            ORDER BY jurisdiction_iso2 ASC, vintage_year ASC
            """,
            (volume,),
        ).fetchall()

        updates: list[tuple[str | None, int, str]] = []
        n = len(rows)
        for i, r in enumerate(rows):
            iso2 = r["jurisdiction_iso2"]
            prev_id = (
                rows[i - 1]["chapter_id"]
                if i > 0 and rows[i - 1]["jurisdiction_iso2"] == iso2
                else None
            )
            has_newer = i + 1 < n and rows[i + 1]["jurisdiction_iso2"] == iso2
            updates.append((prev_id, 1 if has_newer else 0, r["chapter_id"]))

        self._conn.executemany(
            """
            UPDATE incsr_chapters
            SET supersedes_chapter_id = ?, is_superseded = ?
            WHERE chapter_id = ?
            """,
            updates,
        )

    def ingest_vintage_markdown(
        self,
        markdown_text: str,
        vintage_year: int,
        volume: str = "VOL2_MONEY_LAUNDERING",
        source_url: str = "https://www.state.gov/international-narcotics-control-strategy-report/",
    ) -> int:
        if volume not in ("VOL1_NARCOTICS", "VOL2_MONEY_LAUNDERING"):
            raise ValueError(f"Unsupported INCSR volume: '{volume}'")

        sha256 = hashlib.sha256(markdown_text.encode("utf-8")).hexdigest()
        chapters = split_incsr_markdown_into_country_chapters(markdown_text)
        vol_short = "V1" if volume == "VOL1_NARCOTICS" else "V2"

        batch = []
        for iso2, iso3, heading_raw, ln_start, ln_end, body in chapters:
            cid = f"INCSR_{vintage_year}_{vol_short}_{iso2}"
            micro = f"[US-INCSR {vintage_year} {vol_short} | {heading_raw} ({iso2}) | L{ln_start}-{ln_end}]"
            batch.append(
                (
                    cid,
                    volume,
                    vintage_year,
                    iso2,
                    iso3,
                    heading_raw,
                    sha256,
                    source_url,
                    ln_start,
                    ln_end,
                    micro,
                    body,
                )
            )

        with self._conn:
            for row in batch:
                # Clear FTS trigger row cleanly on conflict replace
                self._conn.execute("DELETE FROM incsr_chapters WHERE chapter_id = ?", (row[0],))
                self._conn.execute(
                    """
                    INSERT INTO incsr_chapters (
                        chapter_id, volume, vintage_year, jurisdiction_iso2, jurisdiction_iso3,
                        country_heading_raw, source_doc_sha256, source_url, md_line_start,
                        md_line_end, micro_header, raw_body, supersedes_chapter_id, is_superseded
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0)
                    """,
                    row,
                )
            self._reconcile_supersession(volume)

        return len(batch)

    def ingest_vintage_file(
        self,
        file_path: Path | str,
        vintage_year: int,
        volume: str = "VOL2_MONEY_LAUNDERING",
        source_url: str = "https://www.state.gov/international-narcotics-control-strategy-report/",
    ) -> int:
        from fincrime_research.ingestion.extractor import convert_bytes_to_markdown

        path = Path(file_path)
        raw = path.read_bytes()
        suffix = path.suffix.lower()
        if suffix == ".pdf":
            md = convert_bytes_to_markdown(raw, mime_type="application/pdf")
        elif suffix in (".html", ".htm"):
            md = convert_bytes_to_markdown(raw, mime_type="text/html")
        else:
            md = raw.decode("utf-8", errors="replace")
        return self.ingest_vintage_markdown(md, vintage_year=vintage_year, volume=volume, source_url=source_url)

    def query_active_chapters(
        self,
        jurisdiction_code_or_name: str,
        volume: str | None = None,
        fts_query: str | None = None,
        min_year: int | None = None,
    ) -> list[IncsrChapterRecord]:
        _, parent_iso2, _ = resolve_jurisdiction_codes(jurisdiction_code_or_name)
        clauses = ["c.jurisdiction_iso2 = ?", "c.is_superseded = 0"]
        params: list[object] = [parent_iso2]
        join_sql = ""

        if volume is not None:
            clauses.append("c.volume = ?")
            params.append(volume)
        if min_year is not None:
            clauses.append("c.vintage_year >= ?")
            params.append(min_year)
        if fts_query:
            join_sql = "JOIN incsr_chapters_fts f ON f.rowid = c.rowid"
            clauses.append("incsr_chapters_fts MATCH ?")
            params.append(fts_query)

        sql = f"""
            SELECT c.*
            FROM incsr_chapters c
            {join_sql}
            WHERE {' AND '.join(clauses)}
            ORDER BY c.volume ASC, c.vintage_year DESC
            """  # nosec B608 - static '?' clauses only; values bound via params
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_record(r) for r in rows]

    def get_country_vintage_history(
        self,
        jurisdiction_code_or_name: str,
        volume: str = "VOL2_MONEY_LAUNDERING",
    ) -> tuple[IncsrChapterRecord, ...]:
        _, parent_iso2, _ = resolve_jurisdiction_codes(jurisdiction_code_or_name)
        rows = self._conn.execute(
            """
            SELECT * FROM incsr_chapters
            WHERE jurisdiction_iso2 = ? AND volume = ?
            ORDER BY vintage_year ASC
            """,
            (parent_iso2, volume),
        ).fetchall()
        return tuple(self._row_to_record(r) for r in rows)

    @staticmethod
    def _row_to_record(r: sqlite3.Row) -> IncsrChapterRecord:
        return IncsrChapterRecord(
            chapter_id=r["chapter_id"],
            volume=r["volume"],
            vintage_year=int(r["vintage_year"]),
            jurisdiction_iso2=r["jurisdiction_iso2"],
            jurisdiction_iso3=r["jurisdiction_iso3"],
            country_heading_raw=r["country_heading_raw"],
            source_doc_sha256=r["source_doc_sha256"],
            source_url=r["source_url"],
            md_line_start=int(r["md_line_start"]),
            md_line_end=int(r["md_line_end"]),
            micro_header=r["micro_header"],
            raw_body=r["raw_body"],
            supersedes_chapter_id=r["supersedes_chapter_id"],
            is_superseded=bool(r["is_superseded"]),
        )
