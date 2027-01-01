"""Unit tests for Milestone M4: Crawlberg/Kreuzberg extraction, Markdown FSMs, and LiveEvidenceStore."""

from __future__ import annotations

from fincrime_research.ingestion import (
    CrawlbergKreuzbergExtractor,
    LiveEvidenceStore,
    convert_bytes_to_markdown,
    slice_markdown_by_heading_stack,
    slice_markdown_pipe_tables,
    slice_snapshot_deterministically,
)
from fincrime_research.ledger import FetchResult
from fincrime_research.models import AuthorityTier

SAMPLE_REGULATORY_MD = """# FIAU Annual Supervision Report 2025

## 1. Executive Foreword

General commentary on staffing and budget.

## 2. Beneficial Ownership & Registry Supervision

During FY2025, the Malta Business Registry and FIAU conducted 142 targeted beneficial ownership inspections.

### 2.1 Administrative Penalties Imposed

Administrative penalties totaling EUR 1,450,000 were imposed for breaches of BO accuracy obligations.
However, paragraph 3 carve-outs apply to listed entities on regulated markets.

## 3. Annual STR Filing & Enforcement Matrix

| Jurisdiction | Obliged Sector | STRs Filed FY2025 | YoY Change |
| --- | --- | --- | --- |
| Malta | Credit Institutions | 12,410 | +14% |
| Panama | Corporate Service Providers | 4,820 | +9% |
| Malta | VASP & Crypto | 35,800 | +22% |

## 4. International Conferences

Attended plenary meetings.
"""


def test_heading_stack_fsm_captures_nested_subsections_and_stops_at_sibling():
    slices = slice_markdown_by_heading_stack(
        SAMPLE_REGULATORY_MD,
        trigger_patterns=[r"beneficial ownership"],
        source_id="FIU-MT",
        slot_hint="bo_supervision",
    )
    assert len(slices) == 1
    sl = slices[0]
    assert sl.slice_kind == "HEADING_SECTION"
    assert "2. Beneficial Ownership & Registry Supervision" in sl.micro_header
    # Must include child H3 '2.1 Administrative Penalties Imposed' and its carve-out sentence
    assert "EUR 1,450,000" in sl.raw_body
    assert "However, paragraph 3 carve-outs apply" in sl.raw_body
    # Must stop cleanly before sibling H2 '## 3. Annual STR Filing'
    assert "Annual STR Filing" not in sl.raw_body


def test_heading_stack_fsm_promotes_synthetic_bold_headings_on_flat_cms_pages():
    flat_md = (
        "# Ministry Notice\n\n"
        "**General Background**\n\nIntro text.\n\n"
        "**Beneficial Ownership Register Access**\n\n"
        "Access is granted to competent authorities and obliged entities, not the general public.\n\n"
        "**Contact Details**\n\nEmail info@ministry.gov.\n"
    )
    slices = slice_markdown_by_heading_stack(
        flat_md,
        trigger_patterns=[r"beneficial ownership"],
        source_id="MIN-GOV",
    )
    assert len(slices) == 1
    assert "competent authorities and obliged entities" in slices[0].raw_body
    assert "Contact Details" not in slices[0].raw_body


def test_pipe_table_stitcher_preserves_headers_with_filtered_rows():
    slices = slice_markdown_pipe_tables(
        SAMPLE_REGULATORY_MD,
        trigger_patterns=[r"\bMalta\b"],
        source_id="FIU-MT",
        slot_hint="str_volume",
    )
    assert len(slices) == 1
    tbl = slices[0]
    assert tbl.slice_kind == "PIPE_TABLE"
    lines = tbl.raw_body.splitlines()
    # Row 0 = column headers, Row 1 = separator, Rows 2..3 = the two Malta rows (Panama excluded)
    assert len(lines) == 4
    assert "STRs Filed FY2025" in lines[0]
    assert "Credit Institutions" in lines[2]
    assert "VASP & Crypto" in lines[3]
    assert "Panama" not in tbl.raw_body


def test_extractor_respects_robots_txt_and_persists_slices_to_live_evidence_db():
    html_bytes = (
        b"<html><body><h1>FIU Bulletin 2026</h1>"
        b"<h2>UBO Enforcement</h2><p>Imposed 18 administrative fines in 2025.</p>"
        b"<a href='/reports/NRA_2026.pdf'>Download NRA</a></body></html>"
    )

    def fake_fetch(url: str) -> FetchResult:
        if url == "https://blocked-fiu.gov/robots.txt":
            return FetchResult(url, url, 200, b"User-agent: *\nDisallow: /\n")
        if url == "https://open-fiu.gov/robots.txt":
            return FetchResult(url, url, 200, b"User-agent: *\nAllow: /\n")
        if url == "https://open-fiu.gov/bulletin":
            return FetchResult(url, url, 200, html_bytes)
        return FetchResult(url, url, 404, b"")

    extractor = CrawlbergKreuzbergExtractor(fetcher=fake_fetch, prefer_crawlberg=False)

    blocked_snap = extractor.fetch_and_snapshot(
        "https://blocked-fiu.gov/secret",
        source_id="FIU-XX",
        authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        jurisdiction_iso="XX",
    )
    assert blocked_snap.robots_disallowed is True
    assert slice_snapshot_deterministically(blocked_snap, [r"UBO"]) == []

    open_snap = extractor.fetch_and_snapshot(
        "https://open-fiu.gov/bulletin",
        source_id="FIU-MT",
        authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        jurisdiction_iso="MT",
        pub_date="2026-03-01",
    )
    assert not open_snap.robots_disallowed
    assert "https://open-fiu.gov/reports/NRA_2026.pdf" in open_snap.outbound_pdf_urls

    cands = slice_snapshot_deterministically(open_snap, [r"UBO", r"administrative fines"], slot_hint="bo_fines")
    assert len(cands) >= 1

    with LiveEvidenceStore(":memory:") as store:
        store.save_snapshot_and_slices(blocked_snap, [])
        saved = store.save_snapshot_and_slices(open_snap, cands)
        assert len(saved) >= 1
        assert saved[0].evidence_id.startswith("EV-WEB-FIU-MT_")

        hits = store.query_slices(jurisdiction_iso="MT", fts_query="administrative")
        assert len(hits) >= 1
        assert "18 administrative fines" in hits[0].raw_body


def test_convert_bytes_to_markdown_handles_html_tables():
    raw_html = (
        b"<html><body><h1>Sanctions</h1><table><tr><th>Program</th><th>Active</th></tr>"
        b"<tr><td>Somalia</td><td>Yes</td></tr></table></body></html>"
    )
    md = convert_bytes_to_markdown(raw_html, "text/html")
    assert "Sanctions" in md
    assert "| Somalia | Yes |" in md
