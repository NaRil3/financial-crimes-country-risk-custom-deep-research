"""Unit tests for deterministic ISO URL matching, single-pass harvesting, and escalation logging (UD-012)."""

from __future__ import annotations

import pytest

from fincrime_research.ledger import (
    AuthorityLedgerStore,
    FetchResult,
    SitemapHarvester,
    extract_jurisdictions_from_url,
    extract_vintage_year,
    seed_v03_ledger,
)
from fincrime_research.models import (
    AuthorityTier,
    EscalationRoute,
    IngestionMode,
    JurisdictionLens,
    LedgerSource,
    NonReadableReason,
    SlotClass,
    SupersessionRule,
)


def test_iso_extractor_matches_aliases_offshore_and_iso3_without_locale_false_positives():
    # Leading '/fr/' or '/de/' locale prefixes must NOT trigger France ('FR') or Germany ('DE')
    assert extract_jurisdictions_from_url(
        "https://www.transparency.org/fr/blog/anonymous-whistleblower-reports"
    ) == ()

    # OFAC demonym/legacy names ('burma' -> MM, 'russian' -> RU)
    assert extract_jurisdictions_from_url(
        "https://ofac.treasury.gov/sanctions-programs-and-country-information/burma/"
    ) == ("MM",)
    assert extract_jurisdictions_from_url(
        "https://ofac.treasury.gov/sanctions-programs-and-country-information/russian-harmful-foreign-activities-sanctions/"
    ) == ("RU",)

    # Explicit ISO-3 country hubs (IMF pattern)
    assert extract_jurisdictions_from_url("https://www.imf.org/en/Countries/PAN") == ("PA",)

    # Multi-jurisdiction & offshore/sub-national FinCrime hubs
    assert extract_jurisdictions_from_url(
        "https://gfintegrity.org/report/gold-flows-uganda-dubai-and-british-virgin-islands/"
    ) == ("UG", "AE-DU", "VG")


def test_extract_vintage_year_prefers_url_slug_then_lastmod():
    assert (
        extract_vintage_year(
            "https://www.transparency.org/en/blog/2020/01/2025-corruption-perceptions-index",
            lastmod="2026-02-01",
        )
        == 2025
    )
    assert (
        extract_vintage_year(
            "https://baselgovernance.org/countries/malta",
            lastmod="2026-10-14T09:00:00Z",
        )
        == 2026
    )


def _make_source(
    source_id: str,
    domain: str,
    country_keyed: str = "ISO_DIRECT",
) -> LedgerSource:
    return LedgerSource(
        source_id=source_id,
        name=source_id,
        tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        domains=(domain,),
        ingestion_mode=IngestionMode.SITEMAP_DELTA,
        supersession_rule=SupersessionRule.ANNUAL_VINTAGE,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset({SlotClass.RISK_INDEX, SlotClass.TYPOLOGY}),
        country_keyed=country_keyed,
    )


def test_harvester_indexes_nested_sitemaps_and_queries_by_iso_and_year():
    responses = {
        "https://example-ledger.org/robots.txt": (
            200,
            b"User-agent: *\nAllow: /\nSitemap: https://example-ledger.org/sitemap_index.xml\n",
        ),
        "https://example-ledger.org/sitemap_index.xml": (
            200,
            b"""<?xml version="1.0" encoding="UTF-8"?>
            <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
              <sitemap><loc>https://example-ledger.org/country-sitemap.xml</loc></sitemap>
            </sitemapindex>""",
        ),
        "https://example-ledger.org/country-sitemap.xml": (
            200,
            b"""<?xml version="1.0" encoding="UTF-8"?>
            <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
              <url>
                <loc>https://example-ledger.org/countries/panama-2025.pdf</loc>
                <lastmod>2025-11-10</lastmod>
              </url>
              <url>
                <loc>https://example-ledger.org/countries/panama-2021.pdf</loc>
                <lastmod>2021-06-01</lastmod>
              </url>
              <url>
                <loc>https://example-ledger.org/countries/malta</loc>
                <lastmod>2026-04-02</lastmod>
              </url>
            </urlset>""",
        ),
    }
    calls: list[str] = []

    def fake_fetch(url: str) -> FetchResult:
        calls.append(url)
        st, body = responses.get(url, (404, b""))
        return FetchResult(requested_url=url, final_url=url, status=st, body=body)

    with AuthorityLedgerStore(":memory:") as store:
        src = _make_source("TEST-SRC", "example-ledger.org")
        store.upsert_sources([src])
        harvester = SitemapHarvester(store, fetcher=fake_fetch)
        report = harvester.harvest_domain(src, "example-ledger.org")

        assert not report.escalated
        assert report.urls_indexed == 3
        assert report.iso_tagged_urls == 3
        assert store.list_manual_inventory_queue() == []

        pa_recent = store.query_catalog_urls(jurisdiction_iso="PA", min_year=2024)
        assert len(pa_recent) == 1
        assert pa_recent[0].url == "https://example-ledger.org/countries/panama-2025.pdf"
        assert pa_recent[0].content_type == "PDF"


@pytest.mark.parametrize(
    ("scenario", "mock_map", "expected_reason", "expected_route", "expected_max_calls_per_url"),
    [
        (
            "waf_403_on_robots",
            {"https://blocked.gov/robots.txt": (403, b"Forbidden", None)},
            NonReadableReason.HTTP_403_OR_WAF,
            EscalationRoute.CHROMIUM_OR_HUMAN,
            1,
        ),
        (
            "robots_disallow_all_routes_strictly_to_human_never_chromium",
            {"https://private-reg.org/robots.txt": (200, b"User-agent: *\nDisallow: /\n", None)},
            NonReadableReason.ROBOTS_DISALLOWED,
            EscalationRoute.HUMAN_INVENTORY,
            1,
        ),
        (
            "spa_html_shell_on_sitemap_routes_to_chromium_headless",
            {
                "https://spa-index.net/robots.txt": (200, b"User-agent: *\nAllow: /\n", None),
                "https://spa-index.net/sitemap.xml": (
                    200,
                    b"<!doctype html><html><body><div id='app'></div></body></html>",
                    None,
                ),
                "https://spa-index.net/sitemap_index.xml": (
                    200,
                    b"<!doctype html><html><body><div id='app'></div></body></html>",
                    None,
                ),
                "https://spa-index.net/wp-sitemap.xml": (
                    200,
                    b"<!doctype html><html><body><div id='app'></div></body></html>",
                    None,
                ),
            },
            NonReadableReason.SPA_NON_XML_RESPONSE,
            EscalationRoute.CHROMIUM_HEADLESS,
            1,
        ),
        (
            "spa_shell_only_xml_sitemap_with_zero_country_urls",
            {
                "https://shell-only.net/robots.txt": (
                    200,
                    b"User-agent: *\nSitemap: https://shell-only.net/sitemap.xml\n",
                    None,
                ),
                "https://shell-only.net/sitemap.xml": (
                    200,
                    b"""<?xml version="1.0" encoding="UTF-8"?>
                    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
                      <url><loc>https://shell-only.net/country-detail/</loc></url>
                      <url><loc>https://shell-only.net/faq/</loc></url>
                    </urlset>""",
                    None,
                ),
            },
            NonReadableReason.SPA_SHELL_ONLY_SITEMAP,
            EscalationRoute.CHROMIUM_OR_HUMAN,
            1,
        ),
        (
            "tls_or_transport_failure_fails_fast_without_retries",
            {"https://broken-tls.gov/robots.txt": (None, b"", "SSLError: certificate verify failed")},
            NonReadableReason.TRANSPORT_OR_TLS_ERROR,
            EscalationRoute.HUMAN_INVENTORY,
            1,
        ),
    ],
)
def test_single_pass_zero_retries_and_escalation_routing(
    scenario,
    mock_map,
    expected_reason,
    expected_route,
    expected_max_calls_per_url,
):
    call_counts: dict[str, int] = {}
    domain = next(iter(mock_map)).split("://", 1)[1].split("/", 1)[0]

    def fake_fetch(url: str) -> FetchResult:
        call_counts[url] = call_counts.get(url, 0) + 1
        st, body, err = mock_map.get(url, (404, b"", "HTTP 404"))
        return FetchResult(requested_url=url, final_url=url, status=st, body=body, error=err)

    with AuthorityLedgerStore(":memory:") as store:
        src = _make_source("ESC-SRC", domain, country_keyed="ISO_DIRECT")
        store.upsert_sources([src])
        harvester = SitemapHarvester(store, fetcher=fake_fetch)
        report = harvester.harvest_domain(src, domain)

        # UD-012 invariant: strictly zero persistent retries on any URL
        assert max(call_counts.values()) <= expected_max_calls_per_url, f"Retried URL in {scenario}"
        assert report.escalated
        assert report.escalation_reason == expected_reason
        assert report.escalation_route == expected_route

        queue = store.list_manual_inventory_queue()
        assert len(queue) == 1
        assert queue[0].reason_code == expected_reason
        assert queue[0].escalation_route == expected_route
