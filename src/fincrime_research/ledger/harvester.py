"""
Single-pass robots.txt & XML Sitemap-to-ISO Harvester (UD-005, UD-012).

Design contract (UD-012):
  - Strictly zero persistent retry / backoff loops.
  - Strictly respects `robots.txt` directives (never routes `ROBOTS_DISALLOWED` to Chromium).
  - Unrolls machine-readable `<sitemapindex>` / `<urlset>` documents into `ledger_url_catalog`
    with deterministic ISO 3166-1/3166-2 tags and vintage years.
  - Logs any non-machine-readable domain (403/WAF, non-XML SPA shell, SPA shell-only sitemap,
    missing sitemap, XML parse failure, or TLS/network failure) directly into
    `manual_inventory_queue` for Chromium rendering or human inventory.
"""

from __future__ import annotations

import gzip
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Protocol

from fincrime_research.ledger.iso_matcher import (
    extract_jurisdictions_from_url,
    extract_vintage_year,
    infer_content_type,
)
from fincrime_research.ledger.store import AuthorityLedgerStore, normalize_host
from fincrime_research.models import (
    CatalogUrlEntry,
    EscalationRoute,
    LedgerSource,
    ManualInventoryItem,
    NonReadableReason,
)
from fincrime_research.security import (
    SecurityViolationError,
    safe_gunzip,
    safe_urlopen,
    safe_xml_fromstring,
    validate_http_url,
)

USER_AGENT = (
    "FinCrimeResearchHarvester/0.1 "
    "(+https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research)"
)

_PRIORITY_SITEMAP_RE = re.compile(
    r"(country|countries|report|publicat|advisor|incsr|profile|post|page|document|fiu|cbank)",
    re.IGNORECASE,
)

# Shared multi-department government/open-data mega-portals or opaque numeric-handle
# repositories where full-domain XML sitemap harvesting is inappropriate (handled via
# official structured feeds/REST APIs instead).
MEGA_PORTAL_FEED_DOMAINS: frozenset[str] = frozenset(
    {
        "gov.uk",
        "data.europa.eu",
        "main.un.org",
        "documents.worldbank.org",
        "openknowledge.worldbank.org",
    }
)


@dataclass(frozen=True)
class FetchResult:
    """Single-attempt HTTP response container (never retried)."""

    requested_url: str
    final_url: str
    status: int | None
    body: bytes
    error: str | None = None


class SinglePassFetcher(Protocol):
    """Protocol for single-attempt HTTP fetching (injectable for deterministic unit testing)."""

    def __call__(self, url: str) -> FetchResult: ...


def urllib_single_pass_fetch(
    url: str,
    timeout_sec: int = 12,
    max_bytes: int = 8_000_000,
) -> FetchResult:
    """Perform exactly one HTTP/HTTPS GET without retries, enforcing SSRF and gzip size guards."""
    try:
        validated_url = validate_http_url(url, allow_private_hosts=False, resolve_dns=True)
        req = urllib.request.Request(
            validated_url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/plain,application/xml,text/xml,*/*;q=0.8",
                "Accept-Encoding": "gzip, identity",
            },
        )
        ctx = ssl.create_default_context()
        with safe_urlopen(
            req,
            timeout=timeout_sec,
            ssl_context=ctx,
            allow_private_hosts=False,
            resolve_dns=True,
        ) as resp:
            final_url = resp.geturl()
            encoding = (resp.headers.get("Content-Encoding") or "").lower()
            raw = resp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raw = raw[:max_bytes]
            if encoding == "gzip" or final_url.lower().endswith(".gz"):
                try:
                    raw = safe_gunzip(raw, max_decompressed_bytes=max_bytes * 2)
                except SecurityViolationError:
                    raise
                except OSError:
                    pass
            return FetchResult(
                requested_url=url,
                final_url=final_url,
                status=resp.status,
                body=raw,
                error=None,
            )
    except urllib.error.HTTPError as he:
        return FetchResult(
            requested_url=url,
            final_url=url,
            status=he.code,
            body=b"",
            error=f"HTTP {he.code}",
        )
    except Exception as exc:
        return FetchResult(
            requested_url=url,
            final_url=url,
            status=None,
            body=b"",
            error=f"{type(exc).__name__}: {exc}",
        )


@dataclass(frozen=True)
class DomainHarvestReport:
    """Outcome summary for a single domain harvest pass."""

    source_id: str
    domain: str
    urls_indexed: int
    iso_tagged_urls: int
    escalated: bool
    escalation_reason: NonReadableReason | None = None
    escalation_route: EscalationRoute | None = None


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _parse_robots_txt(text: str, base_url: str):
    sitemaps: list[str] = []
    disallow_all_wildcard = False
    crawl_delay_sec: float | None = None
    active_uas: list[str] = []

    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, val = line.split(":", 1)
        k = key.strip().lower()
        v = val.strip()
        if k == "user-agent":
            active_uas = [v.lower()]
        elif k == "sitemap" and v:
            sitemaps.append(urllib.parse.urljoin(base_url, v))
        elif k == "crawl-delay" and "*" in active_uas:
            try:
                crawl_delay_sec = float(v)
            except ValueError:
                pass
        elif k == "disallow" and "*" in active_uas and v == "/":
            disallow_all_wildcard = True

    rp = urllib.robotparser.RobotFileParser()
    rp.parse(text.splitlines())
    return {
        "sitemaps": list(dict.fromkeys(sitemaps)),
        "disallow_all_wildcard": disallow_all_wildcard,
        "crawl_delay_sec": crawl_delay_sec,
        "rp": rp,
    }


def _parse_sitemap_payload(raw_bytes: bytes) -> tuple[str, list[tuple[str, str | None]], str | None]:
    """
    Parse XML sitemap bytes.
    Returns `(kind, entries[(loc, lastmod)], error_detail)` where `kind` is one of:
    `'sitemapindex'`, `'urlset'`, `'non_xml'`, `'xml_error'`, or `'other_xml'`.
    """
    text = raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff \t\r\n")
    if not text.startswith("<"):
        return "non_xml", [], "Response payload does not start with XML markup."
    head_low = text[:300].lower()
    if head_low.startswith("<!doctype html") or "<html" in head_low:
        return "non_xml", [], "Endpoint returned an HTML document / SPA shell instead of XML."

    try:
        root = safe_xml_fromstring(text)
    except ET.ParseError as exc:
        return "xml_error", [], f"XML parse error: {exc}"

    rtag = _strip_ns(root.tag).lower()
    if rtag not in ("sitemapindex", "urlset"):
        return "other_xml", [], f"Unsupported root XML element <{rtag}>."

    child_tag = "sitemap" if rtag == "sitemapindex" else "url"
    entries: list[tuple[str, str | None]] = []
    for child in root:
        if _strip_ns(child.tag).lower() != child_tag:
            continue
        loc = ""
        lastmod: str | None = None
        for sub in child:
            st = _strip_ns(sub.tag).lower()
            if st == "loc" and sub.text:
                loc = sub.text.strip()
            elif st == "lastmod" and sub.text:
                lastmod = sub.text.strip()
        if loc:
            entries.append((loc, lastmod))
    return rtag, entries, None


class SitemapHarvester:
    """Single-pass robots.txt & XML sitemap harvester with escalation logging (UD-012)."""

    def __init__(
        self,
        store: AuthorityLedgerStore,
        fetcher: SinglePassFetcher = urllib_single_pass_fetch,
        max_index_depth: int = 2,
        max_child_sitemaps: int = 20,
        now_fn: Callable[[], str] | None = None,
    ) -> None:
        self.store = store
        self.fetcher = fetcher
        self.max_index_depth = max_index_depth
        self.max_child_sitemaps = max_child_sitemaps
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc).isoformat())

    def _escalate(
        self,
        source_id: str,
        domain: str,
        target_url: str,
        reason: NonReadableReason,
        route: EscalationRoute,
        detail: str,
        http_status: int | None = None,
    ) -> DomainHarvestReport:
        self.store.log_manual_inventory_item(
            ManualInventoryItem(
                source_id=source_id,
                domain=domain,
                target_url=target_url,
                reason_code=reason,
                escalation_route=route,
                detail=detail,
                logged_at=self._now_fn(),
                http_status=http_status,
            )
        )
        return DomainHarvestReport(
            source_id=source_id,
            domain=domain,
            urls_indexed=0,
            iso_tagged_urls=0,
            escalated=True,
            escalation_reason=reason,
            escalation_route=route,
        )

    def _resolve_robots_single_pass(self, domain: str) -> tuple[str, FetchResult]:
        """Try `https://<domain>/robots.txt`, checking `www.<domain>` only on apex 404."""
        candidates = [f"https://{domain}"]
        if not domain.startswith("www.") and domain.count(".") == 1:
            candidates.append(f"https://www.{domain}")

        first_404: tuple[str, FetchResult] | None = None
        for base in candidates:
            res = self.fetcher(f"{base}/robots.txt")
            if res.status == 200:
                resolved_base = (
                    urllib.parse.urlsplit(res.final_url)
                    ._replace(path="", query="", fragment="")
                    .geturl()
                )
                return resolved_base, res
            if res.status == 404:
                if first_404 is None:
                    first_404 = (base, res)
                continue
            return base, res

        if first_404 is None:
            raise RuntimeError(f"No robots.txt candidates evaluated for domain {domain!r}.")
        return first_404

    def _unroll_sitemap_tree(
        self,
        sm_url: str,
        depth: int,
        visited: set[str],
    ) -> tuple[list[tuple[str, str | None]], str | None, int | None, str | None]:
        """
        Recursively unroll `<sitemapindex>` nodes up to `depth`.
        Returns `(url_entries, failure_kind, http_status, detail)`.
        """
        if sm_url in visited:
            return [], None, 200, None
        visited.add(sm_url)

        try:
            validate_http_url(sm_url, allow_private_hosts=False, resolve_dns=False)
        except SecurityViolationError as exc:
            return [], "transport_error", None, f"Blocked unsafe sitemap URL {sm_url!r}: {exc}"

        res = self.fetcher(sm_url)
        if res.status is None:
            return [], "transport_error", None, res.error or "Transport/TLS failure"
        if res.status in (401, 403):
            return [], "waf_403", res.status, f"HTTP {res.status} on {sm_url}"
        if res.status != 200:
            return [], "http_error", res.status, f"HTTP {res.status} on {sm_url}"

        kind, entries, err_detail = _parse_sitemap_payload(res.body)
        if kind in ("non_xml", "xml_error", "other_xml"):
            return [], kind, res.status, err_detail

        if kind == "urlset":
            return entries, None, 200, None

        # kind == "sitemapindex"
        if depth <= 0:
            return [], None, 200, None

        ranked_children = sorted(
            entries,
            key=lambda item: (0 if _PRIORITY_SITEMAP_RE.search(item[0]) else 1),
        )
        collected: list[tuple[str, str | None]] = []
        last_err: tuple[str | None, int | None, str | None] = (None, None, None)
        for child_url, _ in ranked_children[: self.max_child_sitemaps]:
            c_urls, c_fail, c_status, c_detail = self._unroll_sitemap_tree(
                child_url, depth=depth - 1, visited=visited
            )
            collected.extend(c_urls)
            if c_fail is not None:
                last_err = (c_fail, c_status, c_detail)

        if not collected and last_err[0] is not None:
            return [], last_err[0], last_err[1], last_err[2]
        return collected, None, 200, None

    def harvest_domain(self, source: LedgerSource, domain: str) -> DomainHarvestReport:
        """Execute a single-pass machine harvest for `(source, domain)` without retries."""
        norm_domain = normalize_host(domain)
        now_iso = self._now_fn()

        base_url, rob_res = self._resolve_robots_single_pass(norm_domain)

        if rob_res.status is None:
            self.store.record_domain_recon(norm_domain, None, False, None, (), 0.0, now_iso)
            return self._escalate(
                source.source_id,
                norm_domain,
                rob_res.requested_url,
                NonReadableReason.TRANSPORT_OR_TLS_ERROR,
                EscalationRoute.HUMAN_INVENTORY,
                rob_res.error or "Network/TLS failure fetching robots.txt",
            )

        if rob_res.status in (401, 403):
            self.store.record_domain_recon(
                norm_domain, rob_res.status, False, None, (), 0.0, now_iso
            )
            return self._escalate(
                source.source_id,
                norm_domain,
                rob_res.requested_url,
                NonReadableReason.HTTP_403_OR_WAF,
                EscalationRoute.CHROMIUM_OR_HUMAN,
                f"robots.txt blocked automated HTTP client with HTTP {rob_res.status}",
                http_status=rob_res.status,
            )

        if rob_res.status not in (200, 404):
            self.store.record_domain_recon(
                norm_domain, rob_res.status, False, None, (), 0.0, now_iso
            )
            return self._escalate(
                source.source_id,
                norm_domain,
                rob_res.requested_url,
                NonReadableReason.HTTP_ERROR,
                EscalationRoute.HUMAN_INVENTORY,
                f"Unexpected HTTP {rob_res.status} on robots.txt",
                http_status=rob_res.status,
            )

        robots_text = (
            rob_res.body.decode("utf-8", errors="replace") if rob_res.status == 200 else ""
        )
        parsed_rob = _parse_robots_txt(robots_text, base_url)
        declared_sitemaps: list[str] = parsed_rob["sitemaps"]
        disallow_all: bool = parsed_rob["disallow_all_wildcard"]
        crawl_delay: float | None = parsed_rob["crawl_delay_sec"]
        rp: urllib.robotparser.RobotFileParser = parsed_rob["rp"]

        if disallow_all and not declared_sitemaps:
            self.store.record_domain_recon(
                norm_domain, rob_res.status, True, crawl_delay, (), 0.0, now_iso
            )
            return self._escalate(
                source.source_id,
                norm_domain,
                rob_res.requested_url,
                NonReadableReason.ROBOTS_DISALLOWED,
                EscalationRoute.HUMAN_INVENTORY,
                "Wildcard User-agent disallowed ('Disallow: /') with no declared Sitemap.",
                http_status=rob_res.status,
            )

        candidates = list(declared_sitemaps)
        if not disallow_all:
            for fallback in ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml"):
                cand = f"{base_url}{fallback}"
                if cand not in candidates and rp.can_fetch(USER_AGENT, cand):
                    candidates.append(cand)

        raw_urls: list[tuple[str, str | None]] = []
        working_sitemaps: list[str] = []
        saw_non_xml_url: str | None = None
        saw_waf_403: tuple[str, int] | None = None
        saw_xml_error: tuple[str, str] | None = None
        saw_declared_http_err: tuple[str, int] | None = None
        visited: set[str] = set()

        for sm_url in candidates:
            is_declared = sm_url in declared_sitemaps
            if disallow_all and not is_declared:
                continue

            urls, fail_kind, st, detail = self._unroll_sitemap_tree(
                sm_url, depth=self.max_index_depth, visited=visited
            )
            if urls:
                raw_urls.extend(urls)
                working_sitemaps.append(sm_url)
                if not is_declared:
                    break  # Found working standard fallback sitemap
            elif fail_kind == "waf_403" and saw_waf_403 is None:
                saw_waf_403 = (sm_url, st or 403)
            elif fail_kind == "non_xml" and saw_non_xml_url is None:
                saw_non_xml_url = sm_url
            elif fail_kind == "xml_error" and saw_xml_error is None:
                saw_xml_error = (sm_url, detail or "Invalid XML")
            elif fail_kind == "http_error" and is_declared and saw_declared_http_err is None:
                saw_declared_http_err = (sm_url, st or 500)

        if not raw_urls:
            self.store.record_domain_recon(
                norm_domain, rob_res.status, disallow_all, crawl_delay, declared_sitemaps, 0.0, now_iso
            )
            if saw_waf_403 is not None:
                return self._escalate(
                    source.source_id,
                    norm_domain,
                    saw_waf_403[0],
                    NonReadableReason.HTTP_403_OR_WAF,
                    EscalationRoute.CHROMIUM_OR_HUMAN,
                    f"Sitemap endpoint returned HTTP {saw_waf_403[1]} (CDN/WAF filter).",
                    http_status=saw_waf_403[1],
                )
            if saw_xml_error is not None:
                return self._escalate(
                    source.source_id,
                    norm_domain,
                    saw_xml_error[0],
                    NonReadableReason.XML_PARSE_ERROR,
                    EscalationRoute.HUMAN_INVENTORY,
                    saw_xml_error[1],
                    http_status=200,
                )
            if saw_non_xml_url is not None:
                return self._escalate(
                    source.source_id,
                    norm_domain,
                    saw_non_xml_url,
                    NonReadableReason.SPA_NON_XML_RESPONSE,
                    EscalationRoute.CHROMIUM_HEADLESS,
                    "Sitemap path returned HTML/SPA shell rather than XML.",
                    http_status=200,
                )
            target = saw_declared_http_err[0] if saw_declared_http_err else f"{base_url}/sitemap.xml"
            status_code = saw_declared_http_err[1] if saw_declared_http_err else 404
            return self._escalate(
                source.source_id,
                norm_domain,
                target,
                NonReadableReason.NO_MACHINE_SITEMAP,
                EscalationRoute.CHROMIUM_OR_HUMAN,
                "No machine-readable XML sitemap available on declared or standard paths.",
                http_status=status_code,
            )

        # Deduplicate URLs while preserving order and optional path filter
        path_re = re.compile(source.url_path_filter_regex) if source.url_path_filter_regex else None
        deduped: dict[str, str | None] = {}
        for loc, lastmod in raw_urls:
            if path_re is not None and not path_re.search(urllib.parse.urlsplit(loc).path or ""):
                continue
            if loc not in deduped:
                deduped[loc] = lastmod

        with_lastmod = sum(1 for lm in deduped.values() if lm)
        lastmod_ratio = round(with_lastmod / len(deduped), 3) if deduped else 0.0
        self.store.record_domain_recon(
            norm_domain,
            rob_res.status,
            disallow_all,
            crawl_delay,
            working_sitemaps,
            lastmod_ratio,
            now_iso,
        )

        catalog_entries: list[CatalogUrlEntry] = []
        iso_tagged_count = 0
        for loc, lastmod in deduped.items():
            isos = extract_jurisdictions_from_url(loc)
            if isos:
                iso_tagged_count += 1
            catalog_entries.append(
                CatalogUrlEntry(
                    url=loc,
                    source_id=source.source_id,
                    primary_iso=isos[0] if isos else None,
                    jurisdictions=isos,
                    detected_year=extract_vintage_year(loc, lastmod),
                    lastmod=lastmod,
                    content_type=infer_content_type(loc),
                )
            )

        self.store.upsert_catalog_urls(catalog_entries)

        # Catch client-side SPA portals whose XML sitemap only lists top-level shell routes
        # (e.g., fsi.taxjustice.net with 9 routes or index.baselgovernance.org with 40 routes and 0 country pages).
        if source.country_keyed == "ISO_DIRECT" and len(catalog_entries) < 50 and iso_tagged_count == 0:
            self.store.log_manual_inventory_item(
                ManualInventoryItem(
                    source_id=source.source_id,
                    domain=norm_domain,
                    target_url=working_sitemaps[0],
                    reason_code=NonReadableReason.SPA_SHELL_ONLY_SITEMAP,
                    escalation_route=EscalationRoute.CHROMIUM_OR_HUMAN,
                    detail=(
                        f"Sitemap exposed only {len(catalog_entries)} top-level shell routes "
                        "and 0 ISO-keyed country URLs; inventory via Chromium or bulk dataset."
                    ),
                    logged_at=now_iso,
                    http_status=200,
                )
            )
            return DomainHarvestReport(
                source_id=source.source_id,
                domain=norm_domain,
                urls_indexed=len(catalog_entries),
                iso_tagged_urls=0,
                escalated=True,
                escalation_reason=NonReadableReason.SPA_SHELL_ONLY_SITEMAP,
                escalation_route=EscalationRoute.CHROMIUM_OR_HUMAN,
            )

        return DomainHarvestReport(
            source_id=source.source_id,
            domain=norm_domain,
            urls_indexed=len(catalog_entries),
            iso_tagged_urls=iso_tagged_count,
            escalated=False,
        )

    def harvest_all_ledger_sources(
        self,
        skip_mega_portal_feeds: bool = True,
    ) -> list[DomainHarvestReport]:
        """
        Run a single-pass harvest across unique `(domain -> primary source)` pairs in the store.
        """
        reports: list[DomainHarvestReport] = []
        seen_domains: set[str] = set()
        for source in self.store.list_sources():
            for domain in source.domains:
                norm_dom = normalize_host(domain)
                if norm_dom in seen_domains:
                    continue
                if skip_mega_portal_feeds and norm_dom in MEGA_PORTAL_FEED_DOMAINS:
                    continue
                seen_domains.add(norm_dom)
                reports.append(self.harvest_domain(source, norm_dom))
        return reports
