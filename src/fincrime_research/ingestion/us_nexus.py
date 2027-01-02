"""
US-Nexus (`US-FINCEN-ADV` & `US-OFAC`) Single-Pass `robots.txt`-Compliant Feed Ingester (`UD-018`).

Selects high-signal FinCEN Advisories, Alerts, Financial Trend Analyses, and Section 311/9714/2313a
Special Measures (`www.fincen.gov`) alongside OFAC Sanctions Program overview pages
(`ofac.treasury.gov`), converts them to `SHA-256` Markdown snapshots via `CrawlbergKreuzbergExtractor`,
and slices them into paragraph-bounded `<1,000`-token windows with multi-jurisdiction ISO tags.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Sequence

from fincrime_research.ingestion.extractor import (
    CrawlbergKreuzbergExtractor,
    FrozenMarkdownSnapshot,
)
from fincrime_research.ingestion.live_store import LiveEvidenceStore
from fincrime_research.ingestion.markdown_fsm import (
    MarkdownSliceCandidate,
    slice_markdown_by_heading_stack,
    slice_markdown_pipe_tables,
)
from fincrime_research.ledger.harvester import SinglePassFetcher, urllib_single_pass_fetch
from fincrime_research.models import AuthorityTier, CatalogUrlEntry

_FINCEN_SKIP_SLUGS = frozenset(
    {
        "/resources/advisories",
        "/resources/advisories/sar-advisory-key-terms",
        "/resources/sar-advisory",
        "/resources/suspicious-activity-report-sar-advisory-key-terms",
    }
)

_FINCEN_SIGNAL_PATH_RE = re.compile(
    r"(?:"
    r"/resources/advisories/.+|"
    r"/resources/statutes-and-regulations/special-measures/?$|"
    r"/resources/financial-trend-analyses/?$|"
    r"/news/news-releases/fincen-issues-(?:advisory|supplemental-advisory|alert|supplemental-alert|joint-advisory|financial-trend-analysis|finding|notice|order).*"
    r")",
    re.IGNORECASE,
)

_OFAC_PROGRAM_HUB_RE = re.compile(
    r"^/sanctions-programs-and-country-information/([a-z0-9-]+)/?$",
    re.IGNORECASE,
)
_OFAC_SKIP_HUBS = frozenset(
    {
        "paarss",
        "non-english-translations-of-advisories-and-other-documents",
    }
)


def select_fincen_priority_urls(
    entries: Sequence[CatalogUrlEntry],
    *,
    min_year: int = 2020,
    max_urls: int = 50,
) -> list[CatalogUrlEntry]:
    """Filter and rank `US-FINCEN-ADV` sitemap URLs for Advisories, Alerts, FTAs & 311 orders."""
    matched: list[CatalogUrlEntry] = []
    seen: set[str] = set()
    for e in entries:
        if e.source_id != "US-FINCEN-ADV":
            continue
        path = (urllib.parse.urlsplit(e.url).path or "").rstrip("/")
        if not path or path.lower() in _FINCEN_SKIP_SLUGS:
            continue
        if not _FINCEN_SIGNAL_PATH_RE.search(path):
            continue
        yr = e.detected_year
        if yr is not None and yr < min_year and "special-measures" not in path.lower():
            continue
        canon = e.url.rstrip("/") + "/"
        if canon in seen:
            continue
        seen.add(canon)
        matched.append(e)

    matched.sort(
        key=lambda item: (
            item.lastmod or "",
            item.detected_year or 0,
            item.url,
        ),
        reverse=True,
    )
    return matched[:max_urls]


def select_ofac_program_urls(
    entries: Sequence[CatalogUrlEntry],
    *,
    max_urls: int = 45,
) -> list[CatalogUrlEntry]:
    """Filter `US-OFAC` sitemap entries to top-level Sanctions Program overview hubs."""
    matched: list[CatalogUrlEntry] = []
    seen: set[str] = set()
    for e in entries:
        if e.source_id != "US-OFAC":
            continue
        path = urllib.parse.urlsplit(e.url).path or ""
        m = _OFAC_PROGRAM_HUB_RE.match(path)
        if not m:
            continue
        slug = m.group(1).lower()
        if slug in _OFAC_SKIP_HUBS or slug in seen:
            continue
        seen.add(slug)
        matched.append(e)

    matched.sort(
        key=lambda item: (
            1 if item.primary_iso else 0,
            item.lastmod or "",
            item.url,
        ),
        reverse=True,
    )
    return matched[:max_urls]


def _subdivide_large_candidate(
    cand: MarkdownSliceCandidate,
    max_chars: int,
) -> list[MarkdownSliceCandidate]:
    """
    Split oversized heading sections along blank-line paragraph boundaries so each slice
    stays `<1,000` tokens (`~max_chars`) and receives pinpoint paragraph-level ISO tags.
    """
    if cand.slice_kind != "HEADING_SECTION" or len(cand.raw_body) <= max_chars:
        return [cand]

    lines = cand.raw_body.splitlines()
    chunks: list[MarkdownSliceCandidate] = []
    buf: list[str] = []
    buf_chars = 0
    chunk_start_offset = 0

    for idx, line in enumerate(lines):
        if not line.strip() and buf_chars >= max_chars // 2:
            body_txt = "\n".join(buf).strip()
            if len(body_txt) >= 60:
                chunks.append(
                    MarkdownSliceCandidate(
                        slice_kind="HEADING_SECTION",
                        micro_header=cand.micro_header,
                        raw_body=body_txt,
                        md_line_start=cand.md_line_start + chunk_start_offset,
                        md_line_end=cand.md_line_start + idx,
                        slot_hint=cand.slot_hint,
                    )
                )
            buf = []
            buf_chars = 0
            chunk_start_offset = idx + 1
            continue

        buf.append(line)
        buf_chars += len(line) + 1

    if buf:
        body_txt = "\n".join(buf).strip()
        if len(body_txt) >= 60:
            chunks.append(
                MarkdownSliceCandidate(
                    slice_kind="HEADING_SECTION",
                    micro_header=cand.micro_header,
                    raw_body=body_txt,
                    md_line_start=cand.md_line_start + chunk_start_offset,
                    md_line_end=cand.md_line_end,
                    slot_hint=cand.slot_hint,
                )
            )
    return chunks or [cand]


def slice_us_nexus_snapshot(
    snapshot: FrozenMarkdownSnapshot,
    *,
    max_chars_per_slice: int = 2400,
) -> list[MarkdownSliceCandidate]:
    """
    Deterministically slice a FinCEN Advisory/Alert/311 page or OFAC Sanctions Program page
    into heading-anchored paragraph windows and pipe tables without dropping body sections.
    """
    if snapshot.robots_disallowed or not snapshot.markdown_body.strip():
        return []

    # Match any non-empty section or table row on vetted FinCEN/OFAC advisory & program pages
    heading_slices = slice_markdown_by_heading_stack(
        snapshot.markdown_body,
        trigger_patterns=[r"[A-Za-z]{4,}"],
        source_id=snapshot.source_id,
        max_chars_per_slice=max_chars_per_slice * 4,
    )
    table_slices = slice_markdown_pipe_tables(
        snapshot.markdown_body,
        trigger_patterns=[r"[A-Za-z0-9]{2,}"],
        source_id=snapshot.source_id,
    )

    refined: list[MarkdownSliceCandidate] = []
    for hs in heading_slices:
        for sub in _subdivide_large_candidate(hs, max_chars=max_chars_per_slice):
            if len(sub.raw_body.strip()) >= 60:
                refined.append(sub)
    refined.extend(table_slices)

    if not refined and len(snapshot.markdown_body.strip()) >= 60:
        total_lines = len(snapshot.markdown_body.splitlines())
        full_cand = MarkdownSliceCandidate(
            slice_kind="HEADING_SECTION",
            micro_header=f"[{snapshot.source_id} | {snapshot.title or 'Document'}]",
            raw_body=snapshot.markdown_body.strip(),
            md_line_start=1,
            md_line_end=max(1, total_lines),
        )
        refined.extend(_subdivide_large_candidate(full_cand, max_chars=max_chars_per_slice))

    return refined


@dataclass(frozen=True)
class UsNexusIngestSummary:
    fincen_snapshots_fetched: int
    fincen_slices_saved: int
    ofac_snapshots_fetched: int
    ofac_slices_saved: int
    distinct_jurisdictions_tagged: int


def ingest_us_nexus_entries(
    live_store: LiveEvidenceStore,
    *,
    fincen_entries: Sequence[CatalogUrlEntry],
    ofac_entries: Sequence[CatalogUrlEntry],
    fetcher: SinglePassFetcher = urllib_single_pass_fetch,
    prefer_crawlberg: bool = False,
) -> UsNexusIngestSummary:
    """
    Single-pass `robots.txt`-compliant snapshot & FSM slice ingestion for selected
    `US-FINCEN-ADV` and `US-OFAC` catalog entries.
    """
    extractor = CrawlbergKreuzbergExtractor(
        fetcher=fetcher,
        prefer_crawlberg=prefer_crawlberg,
    )

    fincen_snaps = 0
    fincen_slices = 0
    for entry in fincen_entries:
        pub_dt = (entry.lastmod or "")[:10] or (
            f"{entry.detected_year}-01-01" if entry.detected_year else None
        )
        snap = extractor.fetch_and_snapshot(
            entry.url,
            source_id="US-FINCEN-ADV",
            authority_tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
            jurisdiction_iso=entry.primary_iso,
            pub_date=pub_dt,
        )
        fincen_snaps += 1
        cands = slice_us_nexus_snapshot(snap)
        saved = live_store.save_snapshot_and_slices(snap, cands, auto_tag_text_jurisdictions=True)
        fincen_slices += len(saved)

    ofac_snaps = 0
    ofac_slices = 0
    for entry in ofac_entries:
        pub_dt = (entry.lastmod or "")[:10] or (
            f"{entry.detected_year}-01-01" if entry.detected_year else None
        )
        snap = extractor.fetch_and_snapshot(
            entry.url,
            source_id="US-OFAC",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso=entry.primary_iso,
            pub_date=pub_dt,
        )
        ofac_snaps += 1
        cands = slice_us_nexus_snapshot(snap)
        saved = live_store.save_snapshot_and_slices(snap, cands, auto_tag_text_jurisdictions=True)
        ofac_slices += len(saved)

    distinct_isos = live_store._conn.execute(
        "SELECT COUNT(DISTINCT jurisdiction_iso) FROM live_slice_jurisdictions"
    ).fetchone()[0]

    return UsNexusIngestSummary(
        fincen_snapshots_fetched=fincen_snaps,
        fincen_slices_saved=fincen_slices,
        ofac_snapshots_fetched=ofac_snaps,
        ofac_slices_saved=ofac_slices,
        distinct_jurisdictions_tagged=int(distinct_isos),
    )
