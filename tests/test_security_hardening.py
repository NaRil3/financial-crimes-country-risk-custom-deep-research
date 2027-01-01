"""
Unit tests for defensive network, XML, gzip, and OOXML archive security guards.
"""

from __future__ import annotations

import gzip
import io
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

from fincrime_research.ingestion.extractor import CrawlbergKreuzbergExtractor
from fincrime_research.ledger.harvester import FetchResult, SitemapHarvester, _parse_sitemap_payload
from fincrime_research.ledger.ocindex import parse_ocindex_xlsx_countries
from fincrime_research.ledger.seed_v03 import seed_v03_ledger
from fincrime_research.ledger.store import AuthorityLedgerStore
from fincrime_research.models import AuthorityTier
from fincrime_research.orchestrator import LocalOpenAIGrammarExtractor
from fincrime_research.security import (
    SecurityViolationError,
    normalize_ooxml_member_path,
    safe_gunzip,
    safe_xml_fromstring,
    safe_zip_read,
    validate_http_url,
)
from fincrime_research.validation.gates import LocalOpenAIGrammarJudge


def test_validate_http_url_blocks_non_http_schemes_and_private_targets() -> None:
    # Allowed public HTTPS URL
    assert validate_http_url("https://www.fatf-gafi.org/en/home.html") == "https://www.fatf-gafi.org/en/home.html"

    # Disallowed schemes
    for bad_scheme in (
        "file:///etc/passwd",
        "ftp://example.com/sitemap.xml",
        "javascript:alert(1)",
        "data:text/plain;base64,SGVsbG8=",
    ):
        with pytest.raises(SecurityViolationError, match="scheme"):
            validate_http_url(bad_scheme)

    # Embedded userinfo credentials blocked
    with pytest.raises(SecurityViolationError, match="userinfo"):
        validate_http_url("https://admin:secret@example.com/sitemap.xml")

    # Loopback, link-local metadata, and private RFC-1918 targets blocked on external fetches
    for internal_url in (
        "http://localhost:8080/admin",
        "http://internal.service.local/api",
        "http://127.0.0.1:8080/v1",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/sitemap.xml",
        "http://192.168.1.1/robots.txt",
        "http://[::1]:8000/secret",
    ):
        with pytest.raises(SecurityViolationError):
            validate_http_url(internal_url, allow_private_hosts=False)

    # Local LLM client explicitly allows localhost HTTP/HTTPS but STILL blocks file://
    extractor = LocalOpenAIGrammarExtractor("http://127.0.0.1:8080/v1", model="qwen-test")
    assert extractor.base_url == "http://127.0.0.1:8080/v1"
    with pytest.raises(SecurityViolationError, match="scheme"):
        LocalOpenAIGrammarExtractor("file:///etc/passwd", model="qwen-test")
    with pytest.raises(SecurityViolationError, match="scheme"):
        LocalOpenAIGrammarJudge("file:///etc/shadow", model="qwen-test")


def test_harvester_and_extractor_reject_ssrf_sitemap_and_snapshot_urls(tmp_path: Path) -> None:
    store = AuthorityLedgerStore(tmp_path / "ledger.db")
    seed_v03_ledger(store)
    src = store.list_sources()[0]

    fetched_urls: list[str] = []

    def poisoned_fetcher(url: str) -> FetchResult:
        assert "169.254.169.254" not in url, f"SSRF URL should never reach fetcher: {url}"
        fetched_urls.append(url)
        if url.endswith("/robots.txt"):
            # Poisoned robots.txt pointing Sitemap at AWS IMDS link-local address
            return FetchResult(
                requested_url=url,
                final_url=url,
                status=200,
                body=b"User-agent: *\nSitemap: http://169.254.169.254/latest/meta-data/\n",
            )
        return FetchResult(requested_url=url, final_url=url, status=404, body=b"", error="HTTP 404")

    harvester = SitemapHarvester(store, fetcher=poisoned_fetcher)
    report = harvester.harvest_domain(src, src.domains[0])
    assert report.urls_indexed == 0
    assert report.escalated is True

    snap_extractor = CrawlbergKreuzbergExtractor(
        fetcher=poisoned_fetcher,
        prefer_crawlberg=False,
    )
    snap = snap_extractor.fetch_and_snapshot(
        url="file:///etc/passwd",
        source_id=src.source_id,
        authority_tier=src.tier,
    )
    assert snap.markdown_body == ""
    assert snap.fetch_error is not None
    assert "SecurityViolationError" in snap.fetch_error
    store.close()


def test_safe_xml_rejects_doctype_and_billion_laughs_entity_expansion() -> None:
    billion_laughs = """<?xml version="1.0"?>
    <!DOCTYPE lolz [
      <!ENTITY lol "lol">
      <!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
    ]>
    <urlset><url><loc>https://example.com/&lol2;</loc></url></urlset>
    """
    with pytest.raises(ET.ParseError, match="DOCTYPE and ENTITY"):
        safe_xml_fromstring(billion_laughs)

    kind, entries, detail = _parse_sitemap_payload(billion_laughs.encode("utf-8"))
    assert kind == "xml_error"
    assert entries == []
    assert detail is not None and "DOCTYPE and ENTITY" in detail


def test_safe_gunzip_enforces_decompression_bomb_ceiling() -> None:
    compressed = gzip.compress(b"A" * 50_000)
    assert len(safe_gunzip(compressed, max_decompressed_bytes=60_000)) == 50_000
    with pytest.raises(SecurityViolationError, match="exceeds ceiling"):
        safe_gunzip(compressed, max_decompressed_bytes=10_000)


def test_safe_zip_read_blocks_traversal_and_oversized_xlsx_members(tmp_path: Path) -> None:
    with pytest.raises(SecurityViolationError, match="traversal"):
        normalize_ooxml_member_path("../../etc/passwd")

    xlsx_bomb = tmp_path / "malicious.xlsx"
    with zipfile.ZipFile(xlsx_bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", "<workbook/>")
        zf.writestr("../escape.xml", "<bad/>")
        zf.writestr("xl/huge.xml", "X" * 25_000)

    with zipfile.ZipFile(xlsx_bomb, "r") as zf:
        with pytest.raises(SecurityViolationError, match="traversal"):
            safe_zip_read(zf, "../escape.xml")
        with pytest.raises(SecurityViolationError, match="exceeds cap"):
            safe_zip_read(zf, "xl/huge.xml", max_member_bytes=4_096)

    # Also verify DTD entity injection inside an .xlsx workbook is rejected cleanly
    dtd_xlsx = tmp_path / "dtd_injection.xlsx"
    with zipfile.ZipFile(dtd_xlsx, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0"?><!DOCTYPE workbook [<!ENTITY x "boom">]><workbook/>',
        )
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships/>')

    with pytest.raises(ET.ParseError, match="DOCTYPE and ENTITY"):
        parse_ocindex_xlsx_countries(dtd_xlsx)
