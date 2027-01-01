"""
Country-level authority directory seeders for Egmont Group FIUs and BIS Central Banks (Milestone M2).

Enforces upstream roster sanitation (`UD-012`, `LD-009`):
  - Normalizes jurisdiction labels (stripping `*Suspended*` annotations and parenthetical aliases).
  - Rejects empty URLs, malformed relative URLs (e.g., `"FIUGuyana"`), and self-referential
    voucher links (e.g., Georgia's broken `egmontgroup.org/...` link on Egmont's directory).
  - Escalates invalid/missing roster entries to `manual_inventory_queue` (`HUMAN_INVENTORY`)
    for `fatf_rag.db` (`R.29` / `R.26`) fallback resolution.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Mapping

from fincrime_research.ledger.iso_matcher import resolve_country_label_to_iso
from fincrime_research.ledger.store import AuthorityLedgerStore, normalize_host
from fincrime_research.models import (
    AuthorityTier,
    CountryAuthorityRecord,
    CountryAuthorityRole,
    EscalationRoute,
    ManualInventoryItem,
    NonReadableReason,
)

EGMONT_CANONICAL_ROSTER_URL = "https://egmontgroup.org/members-by-region/"
BIS_CANONICAL_MEMBERS_URL = "https://www.bis.org/about/organisation/members"


@dataclass(frozen=True)
class RosterSeedSummary:
    """Audit summary of a directory seeder run."""

    voucher_source_id: str
    total_rows: int
    seeded_count: int
    escalated_count: int


def _extract_status_note(raw_country_label: str) -> str | None:
    m = re.search(r"\*([^*]+)\*", raw_country_label)
    return m.group(1).strip() if m else None


def _validate_agency_url(raw_url: str, voucher_domains: frozenset[str]) -> tuple[str | None, str | None]:
    """
    Validate an external agency URL from a multilateral directory.
    Returns `(normalized_domain, rejection_reason)`.
    """
    url = (raw_url or "").strip()
    if not url:
        return None, "Roster entry has an empty website URL; resolve from fatf_rag.db R.29/R.26."

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname or "." not in parsed.hostname:
        return None, f"Malformed non-HTTP agency URL '{url}' in upstream directory."

    host = normalize_host(url)
    for v_dom in voucher_domains:
        if host == v_dom or host.endswith(f".{v_dom}"):
            return (
                None,
                f"Upstream directory bug: link '{url}' points back to voucher host '{v_dom}' instead of national agency.",
            )

    return host, None


def seed_directory_entries(
    store: AuthorityLedgerStore,
    entries: Iterable[Mapping[str, str]],
    role: CountryAuthorityRole,
    voucher_source_id: str,
    voucher_evidence_url: str,
    voucher_domains: frozenset[str],
    id_prefix: str,
    now_fn: Callable[[], str] | None = None,
) -> RosterSeedSummary:
    """Validate and seed multilateral roster rows into `country_authorities`."""
    clock = now_fn or (lambda: datetime.now(timezone.utc).isoformat())
    now_iso = clock()

    valid_records: list[CountryAuthorityRecord] = []
    total = 0
    escalated = 0

    for row in entries:
        total += 1
        raw_country = row.get("country", "").strip()
        agency_name = row.get("agency_name", "").strip()
        website_url = row.get("website_url", "").strip()

        iso = resolve_country_label_to_iso(raw_country)
        if iso is None:
            escalated += 1
            store.log_manual_inventory_item(
                ManualInventoryItem(
                    source_id=voucher_source_id,
                    domain=f"unmapped-{total}.invalid",
                    target_url=voucher_evidence_url,
                    reason_code=NonReadableReason.MISSING_OR_INVALID_ROSTER_URL,
                    escalation_route=EscalationRoute.HUMAN_INVENTORY,
                    detail=f"Unmapped jurisdiction label '{raw_country}' for '{agency_name}'.",
                    logged_at=now_iso,
                )
            )
            continue

        host, err_detail = _validate_agency_url(website_url, voucher_domains=voucher_domains)
        if host is None:
            escalated += 1
            store.log_manual_inventory_item(
                ManualInventoryItem(
                    source_id=voucher_source_id,
                    domain=f"{iso.lower()}-missing-{id_prefix.lower()}.roster",
                    target_url=voucher_evidence_url,
                    reason_code=NonReadableReason.MISSING_OR_INVALID_ROSTER_URL,
                    escalation_route=EscalationRoute.HUMAN_INVENTORY,
                    detail=f"[{iso} · {agency_name}] {err_detail}",
                    logged_at=now_iso,
                )
            )
            continue

        valid_records.append(
            CountryAuthorityRecord(
                authority_id=f"{id_prefix}-{iso}",
                jurisdiction_iso=iso,
                role=role,
                agency_name=agency_name,
                domain=host,
                homepage_url=website_url,
                tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                vouched_by_source_id=voucher_source_id,
                vouched_evidence_ref=voucher_evidence_url,
                status_note=_extract_status_note(raw_country),
            )
        )

    store.upsert_country_authorities(valid_records)
    return RosterSeedSummary(
        voucher_source_id=voucher_source_id,
        total_rows=total,
        seeded_count=len(valid_records),
        escalated_count=escalated,
    )


def seed_egmont_fiu_snapshot(
    store: AuthorityLedgerStore,
    snapshot_json_path: Path | str,
) -> RosterSeedSummary:
    payload = json.loads(Path(snapshot_json_path).read_text(encoding="utf-8"))
    return seed_directory_entries(
        store=store,
        entries=payload["entries"],
        role=CountryAuthorityRole.NATIONAL_FIU,
        voucher_source_id="EGMONT-ROSTER",
        voucher_evidence_url=payload["provenance"]["source_url"],
        voucher_domains=frozenset({"egmontgroup.org"}),
        id_prefix="FIU",
    )


def seed_bis_central_bank_snapshot(
    store: AuthorityLedgerStore,
    snapshot_json_path: Path | str,
) -> RosterSeedSummary:
    payload = json.loads(Path(snapshot_json_path).read_text(encoding="utf-8"))
    return seed_directory_entries(
        store=store,
        entries=payload["entries"],
        role=CountryAuthorityRole.CENTRAL_BANK,
        voucher_source_id="BIS-DIRECTORY",
        voucher_evidence_url=payload["provenance"]["source_url"],
        voucher_domains=frozenset({"bis.org"}),
        id_prefix="CB",
    )
