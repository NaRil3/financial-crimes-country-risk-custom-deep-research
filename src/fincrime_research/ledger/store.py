"""SQLite storage, URL catalog, escalation queue, and Gate A validator for the Authority Ledger."""

from __future__ import annotations

import json
import sqlite3
import urllib.parse
from pathlib import Path
from typing import Iterable, Sequence

from fincrime_research.models import (
    AuthorityTier,
    CatalogUrlEntry,
    CountryAuthorityRecord,
    CountryAuthorityRole,
    EscalationRoute,
    GateAFailureCode,
    GateAVerdict,
    IngestionMode,
    JurisdictionLens,
    LedgerSource,
    ManualInventoryItem,
    NonReadableReason,
    SlotClass,
    SupersessionRule,
)

DOMESTIC_AUTHORITY_ALLOWED_CLASSES: frozenset[SlotClass] = frozenset(
    {
        SlotClass.STATUTORY,
        SlotClass.SUPERVISORY_EFFECTIVENESS,
        SlotClass.INCIDENT_ENFORCEMENT,
        SlotClass.TYPOLOGY,
        SlotClass.MACRO_CONTEXT,
        SlotClass.SANCTIONS_DESIGNATION,
    }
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
    country_keyed TEXT NOT NULL,
    url_path_filter_regex TEXT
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
    primary_iso TEXT,
    detected_year INTEGER,
    lastmod TEXT,
    content_type TEXT NOT NULL DEFAULT 'HTML'
);

CREATE INDEX IF NOT EXISTS idx_url_catalog_source_year
    ON ledger_url_catalog(source_id, detected_year);

CREATE TABLE IF NOT EXISTS ledger_url_jurisdictions (
    url TEXT NOT NULL REFERENCES ledger_url_catalog(url) ON DELETE CASCADE,
    jurisdiction_iso TEXT NOT NULL,
    PRIMARY KEY (url, jurisdiction_iso)
);

CREATE INDEX IF NOT EXISTS idx_url_jurisdictions_iso
    ON ledger_url_jurisdictions(jurisdiction_iso);

CREATE TABLE IF NOT EXISTS manual_inventory_queue (
    queue_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    domain TEXT NOT NULL,
    target_url TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    http_status INTEGER,
    escalation_route TEXT NOT NULL CHECK (
        escalation_route IN ('CHROMIUM_HEADLESS', 'CHROMIUM_OR_HUMAN', 'HUMAN_INVENTORY')
    ),
    detail TEXT NOT NULL,
    logged_at TEXT NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0,
    UNIQUE (source_id, domain, reason_code)
);

CREATE TABLE IF NOT EXISTS country_authorities (
    authority_id TEXT PRIMARY KEY,
    jurisdiction_iso TEXT NOT NULL,
    role TEXT NOT NULL,
    agency_name TEXT NOT NULL,
    domain TEXT NOT NULL,
    homepage_url TEXT NOT NULL,
    tier INTEGER NOT NULL DEFAULT 1 CHECK (tier IN (1, 2, 3)),
    vouched_by_source_id TEXT REFERENCES sources(source_id),
    vouched_evidence_ref TEXT,
    status_note TEXT
);

CREATE INDEX IF NOT EXISTS idx_country_authorities_iso
    ON country_authorities(jurisdiction_iso);
CREATE INDEX IF NOT EXISTS idx_country_authorities_domain
    ON country_authorities(domain);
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
    """SQLite-backed Universal Authority Ledger, Sitemap URL Catalog, and Escalation Queue."""

    def __init__(self, db_path: Path | str = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL;")
        self._conn.executescript(SCHEMA_DDL)
        self._migrate_legacy_schema()
        self._conn.execute("PRAGMA foreign_keys = ON;")

    def _migrate_legacy_schema(self) -> None:
        """Idempotently upgrade M1 `authority_ledger.db` files missing M2 `country_authorities` columns."""
        ca_cols = {
            r["name"]
            for r in self._conn.execute("PRAGMA table_info(country_authorities)").fetchall()
        }
        with self._conn:
            if "homepage_url" not in ca_cols:
                self._conn.execute(
                    "ALTER TABLE country_authorities ADD COLUMN homepage_url TEXT NOT NULL DEFAULT ''"
                )
            if "status_note" not in ca_cols:
                self._conn.execute("ALTER TABLE country_authorities ADD COLUMN status_note TEXT")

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
                        jurisdiction_lens, allowed_slot_classes_json, country_keyed,
                        url_path_filter_regex
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_id) DO UPDATE SET
                        name = excluded.name,
                        tier = excluded.tier,
                        ingestion_mode = excluded.ingestion_mode,
                        supersession_rule = excluded.supersession_rule,
                        jurisdiction_lens = excluded.jurisdiction_lens,
                        allowed_slot_classes_json = excluded.allowed_slot_classes_json,
                        country_keyed = excluded.country_keyed,
                        url_path_filter_regex = excluded.url_path_filter_regex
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
                        src.url_path_filter_regex,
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
                    url_path_filter_regex=row["url_path_filter_regex"],
                )
            )
        return results

    def upsert_catalog_urls(self, entries: Iterable[CatalogUrlEntry]) -> int:
        """Persist harvested sitemap URLs and their many-to-many ISO jurisdiction tags."""
        count = 0
        with self._conn:
            for entry in entries:
                self._conn.execute(
                    """
                    INSERT INTO ledger_url_catalog (
                        url, source_id, primary_iso, detected_year, lastmod, content_type
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(url) DO UPDATE SET
                        source_id = excluded.source_id,
                        primary_iso = excluded.primary_iso,
                        detected_year = excluded.detected_year,
                        lastmod = excluded.lastmod,
                        content_type = excluded.content_type
                    """,
                    (
                        entry.url,
                        entry.source_id,
                        entry.primary_iso,
                        entry.detected_year,
                        entry.lastmod,
                        entry.content_type,
                    ),
                )
                for iso in entry.jurisdictions:
                    self._conn.execute(
                        """
                        INSERT OR IGNORE INTO ledger_url_jurisdictions (url, jurisdiction_iso)
                        VALUES (?, ?)
                        """,
                        (entry.url, iso),
                    )
                count += 1
        return count

    def query_catalog_urls(
        self,
        jurisdiction_iso: str | None = None,
        min_year: int | None = None,
        source_ids: Sequence[str] | None = None,
    ) -> list[CatalogUrlEntry]:
        """Lookup pre-indexed URLs by ISO code, optional minimum year, and optional source IDs."""
        clauses: list[str] = []
        params: list[object] = []

        if jurisdiction_iso is not None:
            clauses.append(
                "EXISTS (SELECT 1 FROM ledger_url_jurisdictions j "
                "WHERE j.url = c.url AND j.jurisdiction_iso = ?)"
            )
            params.append(jurisdiction_iso.upper())

        if min_year is not None:
            clauses.append("(c.detected_year IS NULL OR c.detected_year >= ?)")
            params.append(min_year)

        if source_ids:
            placeholders = ",".join("?" for _ in source_ids)
            clauses.append(f"c.source_id IN ({placeholders})")
            params.extend(source_ids)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT c.url, c.source_id, c.primary_iso, c.detected_year, c.lastmod, c.content_type
            FROM ledger_url_catalog c
            {where_sql}
            ORDER BY COALESCE(c.detected_year, 0) DESC, c.url ASC
            """  # nosec B608 - static clauses/'?' placeholders only; values bound via params
        rows = self._conn.execute(sql, params).fetchall()

        results: list[CatalogUrlEntry] = []
        for row in rows:
            iso_rows = self._conn.execute(
                "SELECT jurisdiction_iso FROM ledger_url_jurisdictions WHERE url = ? ORDER BY jurisdiction_iso ASC",
                (row["url"],),
            ).fetchall()
            results.append(
                CatalogUrlEntry(
                    url=row["url"],
                    source_id=row["source_id"],
                    primary_iso=row["primary_iso"],
                    jurisdictions=tuple(r["jurisdiction_iso"] for r in iso_rows),
                    detected_year=row["detected_year"],
                    lastmod=row["lastmod"],
                    content_type=row["content_type"],
                )
            )
        return results

    def record_domain_recon(
        self,
        domain: str,
        robots_status: int | None,
        disallow_all_wildcard: bool,
        crawl_delay_sec: float | None,
        sitemaps: Sequence[str],
        lastmod_ratio: float,
        probed_at: str,
    ) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO domain_recon (
                    domain, robots_status, disallow_all_wildcard, crawl_delay_sec,
                    sitemaps_json, lastmod_ratio, probed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(domain) DO UPDATE SET
                    robots_status = excluded.robots_status,
                    disallow_all_wildcard = excluded.disallow_all_wildcard,
                    crawl_delay_sec = excluded.crawl_delay_sec,
                    sitemaps_json = excluded.sitemaps_json,
                    lastmod_ratio = excluded.lastmod_ratio,
                    probed_at = excluded.probed_at
                """,
                (
                    normalize_host(domain),
                    robots_status,
                    int(disallow_all_wildcard),
                    crawl_delay_sec,
                    json.dumps(list(sitemaps)),
                    lastmod_ratio,
                    probed_at,
                ),
            )

    def log_manual_inventory_item(self, item: ManualInventoryItem) -> None:
        """Record a non-machine-readable site for Chromium or human inventory (UD-012)."""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO manual_inventory_queue (
                    source_id, domain, target_url, reason_code, http_status,
                    escalation_route, detail, logged_at, resolved
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_id, domain, reason_code) DO UPDATE SET
                    target_url = excluded.target_url,
                    http_status = excluded.http_status,
                    escalation_route = excluded.escalation_route,
                    detail = excluded.detail,
                    logged_at = excluded.logged_at,
                    resolved = excluded.resolved
                """,
                (
                    item.source_id,
                    normalize_host(item.domain),
                    item.target_url,
                    item.reason_code.value,
                    item.http_status,
                    item.escalation_route.value,
                    item.detail,
                    item.logged_at,
                    int(item.resolved),
                ),
            )

    def list_manual_inventory_queue(self, unresolved_only: bool = True) -> list[ManualInventoryItem]:
        where_sql = "WHERE resolved = 0" if unresolved_only else ""
        sql = f"""
            SELECT source_id, domain, target_url, reason_code, http_status,
                   escalation_route, detail, logged_at, resolved
            FROM manual_inventory_queue
            {where_sql}
            ORDER BY escalation_route ASC, source_id ASC, domain ASC
            """  # nosec B608 - static boolean clause only
        rows = self._conn.execute(sql).fetchall()
        return [
            ManualInventoryItem(
                source_id=r["source_id"],
                domain=r["domain"],
                target_url=r["target_url"],
                reason_code=NonReadableReason(r["reason_code"]),
                http_status=r["http_status"],
                escalation_route=EscalationRoute(r["escalation_route"]),
                detail=r["detail"],
                logged_at=r["logged_at"],
                resolved=bool(r["resolved"]),
            )
            for r in rows
        ]

    def _matching_sources_for_host(self, host: str) -> list[LedgerSource]:
        if not host:
            return []
        parts = host.split(".")
        candidates = [".".join(parts[i:]) for i in range(len(parts) - 1)]
        placeholders = ",".join("?" for _ in candidates)
        sql = f"""
            SELECT DISTINCT s.*
            FROM source_domains sd
            JOIN sources s ON s.source_id = sd.source_id
            WHERE sd.domain IN ({placeholders})
            ORDER BY LENGTH(sd.domain) DESC, s.tier ASC
            """  # nosec B608 - '?' placeholders only; candidates bound via params
        rows = self._conn.execute(sql, candidates).fetchall()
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
                    url_path_filter_regex=row["url_path_filter_regex"],
                )
            )
        return matched

    def validate_gate_a(
        self,
        url_or_host: str,
        minimum_tier: AuthorityTier,
        slot_class: SlotClass,
        jurisdiction_iso: str | None = None,
    ) -> GateAVerdict:
        """
        Deterministic Validator Gate A:
          1. Evaluates global/multilateral `sources` first, then `country_authorities`
             when `jurisdiction_iso` is supplied (`LD-009`).
          2. Rejects unlisted / unranked open-web domains (`UNRANKED_DOMAIN`).
          3. Verifies source tier meets `minimum_tier` (`TIER_INSUFFICIENT`).
          4. Verifies source is authorized for `slot_class` (`SLOT_CLASS_DISALLOWED`).
        """
        host = normalize_host(url_or_host)
        matches = self._matching_sources_for_host(host)

        if not matches and jurisdiction_iso is not None:
            dom_matches = self._matching_domestic_authorities_for_host(
                host, jurisdiction_iso.upper()
            )
            if dom_matches:
                tier_ok_dom = [d for d in dom_matches if d.tier.satisfies(minimum_tier)]
                if not tier_ok_dom:
                    best_d = dom_matches[0]
                    return GateAVerdict(
                        passed=False,
                        normalized_host=host,
                        source_id=best_d.authority_id,
                        tier=best_d.tier,
                        lens=JurisdictionLens.DOMESTIC_PRIMARY,
                        failure_code=GateAFailureCode.TIER_INSUFFICIENT,
                    )
                best_d = tier_ok_dom[0]
                if slot_class in DOMESTIC_AUTHORITY_ALLOWED_CLASSES:
                    return GateAVerdict(
                        passed=True,
                        normalized_host=host,
                        source_id=best_d.authority_id,
                        tier=best_d.tier,
                        lens=JurisdictionLens.DOMESTIC_PRIMARY,
                        failure_code=None,
                    )
                return GateAVerdict(
                    passed=False,
                    normalized_host=host,
                    source_id=best_d.authority_id,
                    tier=best_d.tier,
                    lens=JurisdictionLens.DOMESTIC_PRIMARY,
                    failure_code=GateAFailureCode.SLOT_CLASS_DISALLOWED,
                )

        if not matches:
            return GateAVerdict(
                passed=False,
                normalized_host=host,
                failure_code=GateAFailureCode.UNRANKED_DOMAIN,
            )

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

    def upsert_country_authorities(self, records: Iterable[CountryAuthorityRecord]) -> int:
        """Insert or update domestic regulator leads in `country_authorities` (Milestone M2)."""
        count = 0
        with self._conn:
            for rec in records:
                self._conn.execute(
                    """
                    INSERT INTO country_authorities (
                        authority_id, jurisdiction_iso, role, agency_name, domain,
                        homepage_url, tier, vouched_by_source_id, vouched_evidence_ref, status_note
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(authority_id) DO UPDATE SET
                        jurisdiction_iso = excluded.jurisdiction_iso,
                        role = excluded.role,
                        agency_name = excluded.agency_name,
                        domain = excluded.domain,
                        homepage_url = excluded.homepage_url,
                        tier = excluded.tier,
                        vouched_by_source_id = excluded.vouched_by_source_id,
                        vouched_evidence_ref = excluded.vouched_evidence_ref,
                        status_note = excluded.status_note
                    """,
                    (
                        rec.authority_id,
                        rec.jurisdiction_iso.upper(),
                        rec.role.value,
                        rec.agency_name,
                        normalize_host(rec.domain),
                        rec.homepage_url,
                        int(rec.tier),
                        rec.vouched_by_source_id,
                        rec.vouched_evidence_ref,
                        rec.status_note,
                    ),
                )
                count += 1
        return count

    def query_country_authorities(
        self,
        jurisdiction_iso: str,
        role: CountryAuthorityRole | None = None,
    ) -> list[CountryAuthorityRecord]:
        clauses = ["jurisdiction_iso = ?"]
        params: list[object] = [jurisdiction_iso.upper()]
        if role is not None:
            clauses.append("role = ?")
            params.append(role.value)
        sql = f"""
            SELECT authority_id, jurisdiction_iso, role, agency_name, domain,
                   homepage_url, tier, vouched_by_source_id, vouched_evidence_ref, status_note
            FROM country_authorities
            WHERE {' AND '.join(clauses)}
            ORDER BY role ASC, authority_id ASC
            """  # nosec B608 - static '?' clauses only; values bound via params
        rows = self._conn.execute(sql, params).fetchall()
        return [
            CountryAuthorityRecord(
                authority_id=r["authority_id"],
                jurisdiction_iso=r["jurisdiction_iso"],
                role=CountryAuthorityRole(r["role"]),
                agency_name=r["agency_name"],
                domain=r["domain"],
                homepage_url=r["homepage_url"],
                tier=AuthorityTier(r["tier"]),
                vouched_by_source_id=r["vouched_by_source_id"],
                vouched_evidence_ref=r["vouched_evidence_ref"],
                status_note=r["status_note"],
            )
            for r in rows
        ]

    def _matching_domestic_authorities_for_host(
        self,
        host: str,
        jurisdiction_iso: str,
    ) -> list[CountryAuthorityRecord]:
        if not host:
            return []
        parts = host.split(".")
        candidates = [".".join(parts[i:]) for i in range(len(parts) - 1)]
        placeholders = ",".join("?" for _ in candidates)
        sql = f"""
            SELECT authority_id, jurisdiction_iso, role, agency_name, domain,
                   homepage_url, tier, vouched_by_source_id, vouched_evidence_ref, status_note
            FROM country_authorities
            WHERE jurisdiction_iso = ? AND domain IN ({placeholders})
            ORDER BY LENGTH(domain) DESC, tier ASC
            """  # nosec B608 - '?' placeholders only; values bound via params
        rows = self._conn.execute(sql, [jurisdiction_iso, *candidates]).fetchall()
        return [
            CountryAuthorityRecord(
                authority_id=r["authority_id"],
                jurisdiction_iso=r["jurisdiction_iso"],
                role=CountryAuthorityRole(r["role"]),
                agency_name=r["agency_name"],
                domain=r["domain"],
                homepage_url=r["homepage_url"],
                tier=AuthorityTier(r["tier"]),
                vouched_by_source_id=r["vouched_by_source_id"],
                vouched_evidence_ref=r["vouched_evidence_ref"],
                status_note=r["status_note"],
            )
            for r in rows
        ]

    def get_country_authority(self, authority_id: str) -> CountryAuthorityRecord | None:
        """Fetch a single seeded `CountryAuthorityRecord` by `authority_id` (used for `vouches_authority` edges)."""
        r = self._conn.execute(
            """
            SELECT authority_id, jurisdiction_iso, role, agency_name, domain,
                   homepage_url, tier, vouched_by_source_id, vouched_evidence_ref, status_note
            FROM country_authorities
            WHERE authority_id = ?
            """,
            (authority_id,),
        ).fetchone()
        if r is None:
            return None
        return CountryAuthorityRecord(
            authority_id=r["authority_id"],
            jurisdiction_iso=r["jurisdiction_iso"],
            role=CountryAuthorityRole(r["role"]),
            agency_name=r["agency_name"],
            domain=r["domain"],
            homepage_url=r["homepage_url"],
            tier=AuthorityTier(r["tier"]),
            vouched_by_source_id=r["vouched_by_source_id"],
            vouched_evidence_ref=r["vouched_evidence_ref"],
            status_note=r["status_note"],
        )

    def mark_inventory_items_resolved(
        self,
        source_id: str,
        domain: str | None = None,
        resolution_note: str | None = None,
    ) -> int:
        """
        Mark matching `manual_inventory_queue` rows `resolved = 1` in SQLite so the database
        queue remains synchronized with `docs/inventory_escalation_queue.md` (`UD-012`, `UD-028`).
        """
        with self._conn:
            if domain is not None:
                norm_dom = normalize_host(domain)
                if resolution_note:
                    cur = self._conn.execute(
                        """
                        UPDATE manual_inventory_queue
                        SET resolved = 1,
                            detail = ?
                        WHERE source_id = ? AND domain = ?
                        """,
                        (resolution_note, source_id, norm_dom),
                    )
                else:
                    cur = self._conn.execute(
                        """
                        UPDATE manual_inventory_queue
                        SET resolved = 1
                        WHERE source_id = ? AND domain = ?
                        """,
                        (source_id, norm_dom),
                    )
            else:
                if resolution_note:
                    cur = self._conn.execute(
                        """
                        UPDATE manual_inventory_queue
                        SET resolved = 1,
                            detail = ?
                        WHERE source_id = ?
                        """,
                        (resolution_note, source_id),
                    )
                else:
                    cur = self._conn.execute(
                        """
                        UPDATE manual_inventory_queue
                        SET resolved = 1
                        WHERE source_id = ?
                        """,
                        (source_id,),
                    )
            return int(cur.rowcount or 0)
