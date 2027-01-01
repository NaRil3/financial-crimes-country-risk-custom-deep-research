"""SQLite storage and deterministic Gate A validator for the Universal Authority Ledger."""

from __future__ import annotations

import json
import sqlite3
import urllib.parse
from pathlib import Path
from typing import Iterable

from fincrime_research.models import (
    AuthorityTier,
    GateAFailureCode,
    GateAVerdict,
    IngestionMode,
    JurisdictionLens,
    LedgerSource,
    SlotClass,
    SupersessionRule,
)

SCHEMA_DDL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sources (
    source_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    tier INTEGER NOT NULL CHECK (tier IN (1, 2, 3)),
    ingestion_mode TEXT NOT NULL,
    supersession_rule TEXT NOT NULL,
    jurisdiction_lens TEXT NOT NULL,
    allowed_slot_classes_json TEXT NOT NULL,
    country_keyed TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_domains (
    domain TEXT NOT NULL,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    PRIMARY KEY (domain, source_id)
);

CREATE INDEX IF NOT EXISTS idx_source_domains_domain ON source_domains(domain);

CREATE TABLE IF NOT EXISTS domain_recon (
    domain TEXT PRIMARY KEY,
    robots_status INTEGER,
    disallow_all_wildcard INTEGER NOT NULL DEFAULT 0,
    crawl_delay_sec REAL,
    sitemaps_json TEXT NOT NULL DEFAULT '[]',
    lastmod_ratio REAL NOT NULL DEFAULT 0.0,
    probed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger_url_catalog (
    url TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    jurisdiction_iso TEXT,
    detected_year INTEGER,
    lastmod TEXT,
    content_type TEXT NOT NULL DEFAULT 'HTML'
);

CREATE INDEX IF NOT EXISTS idx_url_catalog_iso_source
    ON ledger_url_catalog(jurisdiction_iso, source_id);

CREATE TABLE IF NOT EXISTS country_authorities (
    authority_id TEXT PRIMARY KEY,
    jurisdiction_iso TEXT NOT NULL,
    role TEXT NOT NULL,
    agency_name TEXT NOT NULL,
    domain TEXT NOT NULL,
    tier INTEGER NOT NULL DEFAULT 1 CHECK (tier IN (1, 2, 3)),
    vouched_by_source_id TEXT REFERENCES sources(source_id),
    vouched_evidence_ref TEXT
);

CREATE INDEX IF NOT EXISTS idx_country_authorities_iso
    ON country_authorities(jurisdiction_iso);
"""


def normalize_host(url_or_host: str) -> str:
    """Extract lowercase hostname stripped of leading 'www.' and port."""
    candidate = url_or_host.strip()
    if "://" not in candidate:
        candidate = f"https://{candidate}"
    parsed = urllib.parse.urlsplit(candidate)
    host = (parsed.hostname or "").lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


class AuthorityLedgerStore:
    """SQLite-backed Universal Authority Ledger and deterministic Gate A validator."""

    def __init__(self, db_path: Path | str = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL;")
        self._conn.executescript(SCHEMA_DDL)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> AuthorityLedgerStore:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def upsert_sources(self, sources: Iterable[LedgerSource]) -> int:
        count = 0
        with self._conn:
            for src in sources:
                allowed_sorted = sorted(c.value for c in src.allowed_slot_classes)
                self._conn.execute(
                    """
                    INSERT INTO sources (
                        source_id, name, tier, ingestion_mode, supersession_rule,
                        jurisdiction_lens, allowed_slot_classes_json, country_keyed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_id) DO UPDATE SET
                        name = excluded.name,
                        tier = excluded.tier,
                        ingestion_mode = excluded.ingestion_mode,
                        supersession_rule = excluded.supersession_rule,
                        jurisdiction_lens = excluded.jurisdiction_lens,
                        allowed_slot_classes_json = excluded.allowed_slot_classes_json,
                        country_keyed = excluded.country_keyed
                    """,
                    (
                        src.source_id,
                        src.name,
                        int(src.tier),
                        src.ingestion_mode.value,
                        src.supersession_rule.value,
                        src.lens.value,
                        json.dumps(allowed_sorted),
                        src.country_keyed,
                    ),
                )
                self._conn.execute(
                    "DELETE FROM source_domains WHERE source_id = ?",
                    (src.source_id,),
                )
                for dom in src.domains:
                    norm_dom = normalize_host(dom)
                    if norm_dom:
                        self._conn.execute(
                            "INSERT OR IGNORE INTO source_domains (domain, source_id) VALUES (?, ?)",
                            (norm_dom, src.source_id),
                        )
                count += 1
        return count

    def list_sources(self) -> list[LedgerSource]:
        rows = self._conn.execute("SELECT * FROM sources ORDER BY tier ASC, source_id ASC").fetchall()
        results: list[LedgerSource] = []
        for row in rows:
            dom_rows = self._conn.execute(
                "SELECT domain FROM source_domains WHERE source_id = ? ORDER BY domain ASC",
                (row["source_id"],),
            ).fetchall()
            classes = frozenset(SlotClass(c) for c in json.loads(row["allowed_slot_classes_json"]))
            results.append(
                LedgerSource(
                    source_id=row["source_id"],
                    name=row["name"],
                    tier=AuthorityTier(row["tier"]),
                    domains=tuple(d["domain"] for d in dom_rows),
                    ingestion_mode=IngestionMode(row["ingestion_mode"]),
                    supersession_rule=SupersessionRule(row["supersession_rule"]),
                    lens=JurisdictionLens(row["jurisdiction_lens"]),
                    allowed_slot_classes=classes,
                    country_keyed=row["country_keyed"],
                )
            )
        return results

    def _matching_sources_for_host(self, host: str) -> list[LedgerSource]:
        """Match exact domain or parent domain suffix (e.g., global.wildeye.oxpeckers.org -> oxpeckers.org)."""
        if not host:
            return []
        parts = host.split(".")
        candidates = [".".join(parts[i:]) for i in range(len(parts) - 1)]
        placeholders = ",".join("?" for _ in candidates)
        rows = self._conn.execute(
            f"""
            SELECT DISTINCT s.*
            FROM source_domains sd
            JOIN sources s ON s.source_id = sd.source_id
            WHERE sd.domain IN ({placeholders})
            ORDER BY LENGTH(sd.domain) DESC, s.tier ASC
            """,
            candidates,
        ).fetchall()
        matched: list[LedgerSource] = []
        seen: set[str] = set()
        for row in rows:
            sid = row["source_id"]
            if sid in seen:
                continue
            seen.add(sid)
            classes = frozenset(SlotClass(c) for c in json.loads(row["allowed_slot_classes_json"]))
            matched.append(
                LedgerSource(
                    source_id=sid,
                    name=row["name"],
                    tier=AuthorityTier(row["tier"]),
                    domains=(),
                    ingestion_mode=IngestionMode(row["ingestion_mode"]),
                    supersession_rule=SupersessionRule(row["supersession_rule"]),
                    lens=JurisdictionLens(row["jurisdiction_lens"]),
                    allowed_slot_classes=classes,
                    country_keyed=row["country_keyed"],
                )
            )
        return matched

    def validate_gate_a(
        self,
        url_or_host: str,
        minimum_tier: AuthorityTier,
        slot_class: SlotClass,
    ) -> GateAVerdict:
        """
        Deterministic Validator Gate A:
          1. Rejects unlisted / unranked open-web domains (`UNRANKED_DOMAIN`).
          2. Verifies source tier meets `minimum_tier` (`TIER_INSUFFICIENT`).
          3. Verifies source is authorized for `slot_class` (`SLOT_CLASS_DISALLOWED`).
        """
        host = normalize_host(url_or_host)
        matches = self._matching_sources_for_host(host)
        if not matches:
            return GateAVerdict(
                passed=False,
                normalized_host=host,
                failure_code=GateAFailureCode.UNRANKED_DOMAIN,
            )

        # Evaluate candidate ledger entries sharing a domain (e.g., worldbank.org core vs. WGI)
        tier_ok_matches = [m for m in matches if m.tier.satisfies(minimum_tier)]
        if not tier_ok_matches:
            best = matches[0]
            return GateAVerdict(
                passed=False,
                normalized_host=host,
                source_id=best.source_id,
                tier=best.tier,
                lens=best.lens,
                failure_code=GateAFailureCode.TIER_INSUFFICIENT,
            )

        for candidate in tier_ok_matches:
            if slot_class in candidate.allowed_slot_classes:
                return GateAVerdict(
                    passed=True,
                    normalized_host=host,
                    source_id=candidate.source_id,
                    tier=candidate.tier,
                    lens=candidate.lens,
                    failure_code=None,
                )

        best_tier_match = tier_ok_matches[0]
        return GateAVerdict(
            passed=False,
            normalized_host=host,
            source_id=best_tier_match.source_id,
            tier=best_tier_match.tier,
            lens=best_tier_match.lens,
            failure_code=GateAFailureCode.SLOT_CLASS_DISALLOWED,
        )
