"""
SQLite Live Evidence Vault (`live_evidence.db` — Milestone M4).

Mirrors `fatf_rag.db` primitives (`micro_header`, `raw_body`, `md_line_start–md_line_end`,
FTS5 BM25 lexical index, and deterministic `EV-WEB-<slice_id>` Evidence IDs) for web and PDF
snapshots sliced by the Markdown Heading-Stack and Pipe-Table FSMs.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from fincrime_research.ingestion.extractor import FrozenMarkdownSnapshot
from fincrime_research.ingestion.markdown_fsm import MarkdownSliceCandidate
from fincrime_research.models import AuthorityTier

LIVE_EVIDENCE_DDL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS web_snapshots (
    snapshot_sha256 TEXT PRIMARY KEY,
    source_url TEXT NOT NULL,
    source_id TEXT NOT NULL,
    jurisdiction_iso TEXT,
    authority_tier INTEGER NOT NULL CHECK (authority_tier IN (1, 2, 3)),
    pub_date TEXT,
    fetched_at TEXT NOT NULL,
    title TEXT,
    http_status INTEGER,
    robots_disallowed INTEGER NOT NULL DEFAULT 0 CHECK (robots_disallowed IN (0, 1)),
    fetch_error TEXT,
    raw_markdown TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS live_slices (
    slice_id TEXT PRIMARY KEY,
    snapshot_sha256 TEXT NOT NULL REFERENCES web_snapshots(snapshot_sha256) ON DELETE CASCADE,
    source_id TEXT NOT NULL,
    source_url TEXT NOT NULL,
    jurisdiction_iso TEXT,
    authority_tier INTEGER NOT NULL CHECK (authority_tier IN (1, 2, 3)),
    pub_date TEXT,
    slice_kind TEXT NOT NULL CHECK (slice_kind IN ('HEADING_SECTION', 'PIPE_TABLE')),
    slot_hint TEXT,
    md_line_start INTEGER NOT NULL,
    md_line_end INTEGER NOT NULL,
    micro_header TEXT NOT NULL,
    raw_body TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_live_slices_lookup
    ON live_slices (jurisdiction_iso, slot_hint, source_id);

CREATE VIRTUAL TABLE IF NOT EXISTS live_slices_fts USING fts5(
    slice_id UNINDEXED,
    micro_header,
    raw_body,
    content='live_slices',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS live_slices_ai AFTER INSERT ON live_slices BEGIN
    INSERT INTO live_slices_fts(rowid, slice_id, micro_header, raw_body)
    VALUES (new.rowid, new.slice_id, new.micro_header, new.raw_body);
END;

CREATE TRIGGER IF NOT EXISTS live_slices_ad AFTER DELETE ON live_slices BEGIN
    INSERT INTO live_slices_fts(live_slices_fts, rowid, slice_id, micro_header, raw_body)
    VALUES ('delete', old.rowid, old.slice_id, old.micro_header, old.raw_body);
END;
"""


@dataclass(frozen=True)
class LiveEvidenceSlice:
    """Persisted web/PDF slice with deterministic `EV-WEB-<slice_id>` Evidence ID."""

    slice_id: str
    snapshot_sha256: str
    source_id: str
    source_url: str
    jurisdiction_iso: str | None
    authority_tier: AuthorityTier
    pub_date: str | None
    slice_kind: str
    slot_hint: str | None
    md_line_start: int
    md_line_end: int
    micro_header: str
    raw_body: str

    @property
    def evidence_id(self) -> str:
        return f"EV-WEB-{self.slice_id}"


class LiveEvidenceStore:
    """SQLite store for frozen Crawlberg/Kreuzberg snapshots and deterministic FSM slices."""

    def __init__(self, db_path: Path | str = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL;")
        self._conn.executescript(LIVE_EVIDENCE_DDL)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> LiveEvidenceStore:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def save_snapshot_and_slices(
        self,
        snapshot: FrozenMarkdownSnapshot,
        candidates: Sequence[MarkdownSliceCandidate],
    ) -> list[LiveEvidenceSlice]:
        """Persist `snapshot` (including `ROBOTS_DISALLOWED` audit logs) and its FSM slices."""
        persisted: list[LiveEvidenceSlice] = []
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO web_snapshots (
                    snapshot_sha256, source_url, source_id, jurisdiction_iso,
                    authority_tier, pub_date, fetched_at, title, http_status,
                    robots_disallowed, fetch_error, raw_markdown
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(snapshot_sha256) DO UPDATE SET
                    fetched_at = excluded.fetched_at,
                    pub_date = COALESCE(excluded.pub_date, web_snapshots.pub_date)
                """,
                (
                    snapshot.snapshot_sha256,
                    snapshot.source_url,
                    snapshot.source_id,
                    snapshot.jurisdiction_iso,
                    int(snapshot.authority_tier),
                    snapshot.pub_date,
                    snapshot.fetched_at,
                    snapshot.title,
                    snapshot.http_status,
                    int(snapshot.robots_disallowed),
                    snapshot.fetch_error,
                    snapshot.markdown_body,
                ),
            )

            for cand in candidates:
                digest = hashlib.sha256(
                    f"{snapshot.snapshot_sha256}:{cand.slice_kind}:{cand.md_line_start}:{cand.md_line_end}:{cand.raw_body}".encode(
                        "utf-8"
                    )
                ).hexdigest()[:12]
                slice_id = f"{snapshot.source_id}_{digest}"
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO live_slices (
                        slice_id, snapshot_sha256, source_id, source_url,
                        jurisdiction_iso, authority_tier, pub_date, slice_kind,
                        slot_hint, md_line_start, md_line_end, micro_header, raw_body
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        slice_id,
                        snapshot.snapshot_sha256,
                        snapshot.source_id,
                        snapshot.source_url,
                        snapshot.jurisdiction_iso,
                        int(snapshot.authority_tier),
                        snapshot.pub_date,
                        cand.slice_kind,
                        cand.slot_hint,
                        cand.md_line_start,
                        cand.md_line_end,
                        cand.micro_header,
                        cand.raw_body,
                    ),
                )
                persisted.append(
                    LiveEvidenceSlice(
                        slice_id=slice_id,
                        snapshot_sha256=snapshot.snapshot_sha256,
                        source_id=snapshot.source_id,
                        source_url=snapshot.source_url,
                        jurisdiction_iso=snapshot.jurisdiction_iso,
                        authority_tier=snapshot.authority_tier,
                        pub_date=snapshot.pub_date,
                        slice_kind=cand.slice_kind,
                        slot_hint=cand.slot_hint,
                        md_line_start=cand.md_line_start,
                        md_line_end=cand.md_line_end,
                        micro_header=cand.micro_header,
                        raw_body=cand.raw_body,
                    )
                )
        return persisted

    def query_slices(
        self,
        jurisdiction_iso: str | None = None,
        slot_hint: str | None = None,
        fts_query: str | None = None,
        limit: int = 10,
    ) -> list[LiveEvidenceSlice]:
        clauses: list[str] = []
        params: list[object] = []
        join_sql = ""

        if jurisdiction_iso is not None:
            clauses.append("s.jurisdiction_iso = ?")
            params.append(jurisdiction_iso.upper())
        if slot_hint is not None:
            clauses.append("s.slot_hint = ?")
            params.append(slot_hint)
        if fts_query:
            join_sql = "JOIN live_slices_fts f ON f.rowid = s.rowid"
            clauses.append("live_slices_fts MATCH ?")
            params.append(fts_query)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_sql = "ORDER BY bm25(live_slices_fts) ASC" if fts_query else "ORDER BY s.md_line_start ASC"
        params.append(limit)

        sql = f"""
            SELECT s.*
            FROM live_slices s
            {join_sql}
            {where_sql}
            {order_sql}
            LIMIT ?
            """  # nosec B608 - static SQL clauses only; user inputs bound via params
        rows = self._conn.execute(sql, params).fetchall()
        return [
            LiveEvidenceSlice(
                slice_id=r["slice_id"],
                snapshot_sha256=r["snapshot_sha256"],
                source_id=r["source_id"],
                source_url=r["source_url"],
                jurisdiction_iso=r["jurisdiction_iso"],
                authority_tier=AuthorityTier(r["authority_tier"]),
                pub_date=r["pub_date"],
                slice_kind=r["slice_kind"],
                slot_hint=r["slot_hint"],
                md_line_start=int(r["md_line_start"]),
                md_line_end=int(r["md_line_end"]),
                micro_header=r["micro_header"],
                raw_body=r["raw_body"],
            )
            for r in rows
        ]
