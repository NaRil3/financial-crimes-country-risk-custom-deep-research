"""
Deterministic Chain-of-Trust Domestic Authority Bootstrap from `fatf_rag.db` (Milestone M2).

Extracts vouched domestic agency domains directly from active (`is_superseded = 0`)
FATF/FSRB Mutual Evaluation and Follow-Up Report chunks:
  - `R.29` -> `NATIONAL_FIU` (backfills missing/broken Egmont roster URLs such as Georgia/Mexico)
  - `R.26` -> `CENTRAL_BANK` (backfills non-BIS central banks / prudential supervisors)
  - `R.24` -> `UBO_COMPANY_REGISTRY` (seeds commercial / beneficial-ownership registries)
  - `R.15` -> `SECURITIES_VASP_REGULATOR` (seeds VASP / securities licensing supervisors)

Every bootstrapped authority records `vouched_by_source_id = 'FATF-MER-FUR'` and the exact
`EV-FATF-<chunk_id>` citation in `vouched_evidence_ref`.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import TYPE_CHECKING, Iterable

from fincrime_research.ledger.iso_matcher import ISO3_TO_ISO2
from fincrime_research.ledger.store import AuthorityLedgerStore, normalize_host
from fincrime_research.models import (
    AuthorityTier,
    CountryAuthorityRecord,
    CountryAuthorityRole,
)

if TYPE_CHECKING:
    from fincrime_research.vault.fatf_bridge import FatfVaultClient

_URL_IN_TEXT_RE = re.compile(
    r"https?://[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/[^\s)\]>\"',;]*)?",
    re.IGNORECASE,
)

# Multilateral / reference hosts excluded when scanning MER/FUR footnotes for domestic regulator URLs
_EXCLUDED_NON_DOMESTIC_HOSTS: frozenset[str] = frozenset(
    {
        "fatf-gafi.org",
        "coe.int",
        "apgml.org",
        "gafilat.org",
        "menafatf.org",
        "esaamlg.org",
        "giaba.org",
        "cfatf-gafic.org",
        "eurasiangroup.org",
        "imf.org",
        "worldbank.org",
        "oecd.org",
        "un.org",
        "unodc.org",
        "europa.eu",
        "egmontgroup.org",
        "bis.org",
        "transparency.org",
        "baselgovernance.org",
    }
)

_METRIC_TO_ROLE: tuple[tuple[str, CountryAuthorityRole, str], ...] = (
    ("R.29", CountryAuthorityRole.NATIONAL_FIU, "FIU-FATF"),
    ("R.26", CountryAuthorityRole.CENTRAL_BANK, "CB-FATF"),
    ("R.24", CountryAuthorityRole.UBO_COMPANY_REGISTRY, "UBO-FATF"),
    ("R.15", CountryAuthorityRole.SECURITIES_VASP_REGULATOR, "VASP-FATF"),
)


def _is_non_domestic_host(host: str) -> bool:
    for excl in _EXCLUDED_NON_DOMESTIC_HOSTS:
        if host == excl or host.endswith(f".{excl}"):
            return True
    return False


def extract_domestic_urls_from_text(text: str) -> list[tuple[str, str]]:
    """Return ordered unique `(normalized_domain, homepage_url)` pairs found in chunk text."""
    found: list[tuple[str, str]] = []
    seen_hosts: set[str] = set()
    for m in _URL_IN_TEXT_RE.finditer(text):
        raw_u = m.group(0).rstrip(".,;:)]")
        host = normalize_host(raw_u)
        if not host or "." not in host or _is_non_domestic_host(host) or host in seen_hosts:
            continue
        parsed = urllib.parse.urlsplit(raw_u)
        root_url = f"{parsed.scheme}://{parsed.netloc}/"
        seen_hosts.add(host)
        found.append((host, root_url))
    return found


def bootstrap_authorities_from_fatf_vault(
    store: AuthorityLedgerStore,
    vault: FatfVaultClient,
    iso3_filter: Iterable[str] | None = None,
    only_fill_missing_roles: bool = True,
) -> int:
    """
    Scan active `R.29`, `R.26`, `R.24`, and `R.15` chunks in `vault` and seed vouched
    domestic agency domains into `store.country_authorities`.
    """
    if iso3_filter is not None:
        target_iso3s = sorted({c.upper() for c in iso3_filter if c.upper() in ISO3_TO_ISO2})
    else:
        rows = vault._conn.execute(
            "SELECT DISTINCT jurisdiction_iso FROM chunks WHERE is_superseded = 0 ORDER BY jurisdiction_iso ASC"
        ).fetchall()
        target_iso3s = [r["jurisdiction_iso"] for r in rows if r["jurisdiction_iso"] in ISO3_TO_ISO2]

    records_to_upsert: list[CountryAuthorityRecord] = []

    for iso3 in target_iso3s:
        iso2 = ISO3_TO_ISO2[iso3]
        active_year = vault.resolve_active_methodology_year(iso3)
        year_clause = "AND methodology_year = ?" if active_year is not None else ""

        for metric_id, role, prefix in _METRIC_TO_ROLE:
            if only_fill_missing_roles and store.query_country_authorities(iso2, role=role):
                continue

            params: list[object] = [iso3, metric_id]
            if active_year is not None:
                params.append(active_year)

            sql = f"""
                SELECT chunk_id, raw_body
                FROM chunks
                WHERE jurisdiction_iso = ?
                  AND primary_metric = ?
                  AND is_superseded = 0
                  {year_clause}
                ORDER BY publication_date DESC, page_start ASC
                """  # nosec B608 - static year_clause only; values bound via params
            chunk_rows = vault._conn.execute(sql, params).fetchall()

            matched_domain: tuple[str, str, str] | None = None
            for ch in chunk_rows:
                urls = extract_domestic_urls_from_text(ch["raw_body"])
                if urls:
                    dom, root_u = urls[0]
                    matched_domain = (dom, root_u, ch["chunk_id"])
                    break

            if matched_domain is not None:
                dom, root_u, chunk_id = matched_domain
                records_to_upsert.append(
                    CountryAuthorityRecord(
                        authority_id=f"{prefix}-{iso2}",
                        jurisdiction_iso=iso2,
                        role=role,
                        agency_name=f"{iso2} {role.value} (vouched in {metric_id}: {dom})",
                        domain=dom,
                        homepage_url=root_u,
                        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                        vouched_by_source_id="FATF-MER-FUR",
                        vouched_evidence_ref=f"EV-FATF-{chunk_id}",
                        status_note="Bootstrapped from FATF/FSRB chunk URL",
                    )
                )

    return store.upsert_country_authorities(records_to_upsert)
