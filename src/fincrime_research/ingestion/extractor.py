"""
Crawlberg / Kreuzberg (`xberg-io`) Web & PDF-to-Markdown Snapshot Extractor (Milestone M4).

Respects `UD-009` and `UD-012`:
  - Strictly enforces `robots.txt` prior to fetching (`retry_count=0`, zero persistent retries).
  - Uses `crawlberg` Python bindings when installed; falls back seamlessly to single-pass HTTP
    + `kreuzberg` (Rust HTML/PDF-to-Markdown extractor) or stdlib HTML linearizer.
  - Content-addresses every frozen Markdown document with `SHA-256` as the canonical web
    `Source Snapshot`, extracting headings and outbound `.pdf` links up front.
"""

from __future__ import annotations

import asyncio
import hashlib
import html.parser
import re
import urllib.parse
import urllib.robotparser
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from fincrime_research.ledger.harvester import (
    USER_AGENT,
    SinglePassFetcher,
    urllib_single_pass_fetch,
)
from fincrime_research.models import AuthorityTier
from fincrime_research.security import SecurityViolationError, validate_http_url

_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
_HTML_PDF_HREF_RE = re.compile(r"""href=["']([^"']+\.pdf(?:\?[^"']*)?)["']""", re.IGNORECASE)
_MD_PDF_LINK_RE = re.compile(r"""\]\(([^)\s]+\.pdf(?:\?[^)\s]*)?)\)""", re.IGNORECASE)


@dataclass(frozen=True)
class FrozenMarkdownSnapshot:
    """Immutable, content-addressed (`SHA-256`) Markdown snapshot of a fetched web page or PDF."""

    snapshot_sha256: str
    source_url: str
    source_id: str
    jurisdiction_iso: str | None
    authority_tier: AuthorityTier
    pub_date: str | None
    fetched_at: str
    title: str | None
    markdown_body: str
    headings: tuple[str, ...]
    outbound_pdf_urls: tuple[str, ...]
    http_status: int | None = 200
    robots_disallowed: bool = False
    fetch_error: str | None = None


class _StdlibHtmlToMarkdownParser(html.parser.HTMLParser):
    """Lightweight stdlib HTML-to-Markdown fallback used only if `kreuzberg` is absent."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "nav", "footer", "aside"})
    _HEADING_TAGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._lines: list[str] = []
        self._buf: list[str] = []
        self._in_table_row = False
        self._row_cells: list[str] = []
        self._in_cell = False
        self._table_rows_emitted = 0

    def _flush_paragraph(self, prefix: str = "") -> None:
        text = " ".join("".join(self._buf).split())
        self._buf.clear()
        if text:
            self._lines.append(f"{prefix}{text}")

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in self._HEADING_TAGS or t in ("p", "li", "div", "section", "article"):
            self._flush_paragraph()
        elif t == "table":
            self._flush_paragraph()
            self._table_rows_emitted = 0
        elif t == "tr":
            self._in_table_row = True
            self._row_cells = []
        elif t in ("th", "td") and self._in_table_row:
            self._in_cell = True
            self._buf.clear()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t in self._HEADING_TAGS:
            hashes = "#" * self._HEADING_TAGS[t]
            self._flush_paragraph(prefix=f"{hashes} ")
            self._lines.append("")
        elif t == "li":
            self._flush_paragraph(prefix="- ")
        elif t in ("p", "div", "section", "article"):
            self._flush_paragraph()
            self._lines.append("")
        elif t in ("th", "td") and self._in_cell:
            cell_txt = " ".join("".join(self._buf).split()).replace("|", "\\|")
            self._buf.clear()
            self._row_cells.append(cell_txt)
            self._in_cell = False
        elif t == "tr" and self._in_table_row:
            if any(self._row_cells):
                self._lines.append("| " + " | ".join(self._row_cells) + " |")
                if self._table_rows_emitted == 0:
                    self._lines.append("| " + " | ".join("---" for _ in self._row_cells) + " |")
                self._table_rows_emitted += 1
            self._in_table_row = False
            self._row_cells = []
        elif t == "table":
            self._lines.append("")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._buf.append(data)

    def get_markdown(self) -> str:
        self._flush_paragraph()
        cleaned: list[str] = []
        prev_blank = False
        for line in self._lines:
            if not line.strip():
                if not prev_blank:
                    cleaned.append("")
                prev_blank = True
            else:
                cleaned.append(line)
                prev_blank = False
        return "\n".join(cleaned).strip()


def convert_bytes_to_markdown(raw_bytes: bytes, mime_type: str = "text/html") -> str:
    """
    Convert HTML, PDF, or Markdown bytes into clean Markdown using `kreuzberg` (Rust core)
    when installed, falling back to stdlib HTML conversion for HTML/Markdown payloads.
    """
    mime_clean = mime_type.split(";", 1)[0].strip().lower()
    if mime_clean in ("text/markdown", "text/plain"):
        return raw_bytes.decode("utf-8", errors="replace").replace("\r\n", "\n").strip()

    try:
        import kreuzberg

        cfg = kreuzberg.ExtractionConfig(output_format=kreuzberg.OutputFormat.MARKDOWN)
        res = kreuzberg.extract_bytes_sync(raw_bytes, mime_clean, cfg)
        return res.content.replace("\r\n", "\n").strip()
    except ImportError:
        if mime_clean == "application/pdf":
            raise RuntimeError("PDF extraction requires `kreuzberg` to be installed.")
        parser = _StdlibHtmlToMarkdownParser()
        parser.feed(raw_bytes.decode("utf-8", errors="replace"))
        return parser.get_markdown()


def extract_markdown_headings(markdown_text: str) -> tuple[str, ...]:
    return tuple(
        f"{m.group(1)} {m.group(2).strip()}"
        for m in _MD_HEADING_RE.finditer(markdown_text)
    )


def extract_outbound_pdf_urls(
    markdown_text: str,
    base_url: str,
    raw_html_text: str | None = None,
) -> tuple[str, ...]:
    found: list[str] = []
    for m in _MD_PDF_LINK_RE.finditer(markdown_text):
        abs_u = urllib.parse.urljoin(base_url, m.group(1))
        if abs_u not in found:
            found.append(abs_u)
    if raw_html_text:
        for m in _HTML_PDF_HREF_RE.finditer(raw_html_text):
            abs_u = urllib.parse.urljoin(base_url, m.group(1))
            if abs_u not in found:
                found.append(abs_u)
    return tuple(found)


class CrawlbergKreuzbergExtractor:
    """
    Single-pass `robots.txt`-compliant web/PDF snapshotter powered by `crawlberg` & `kreuzberg`.
    """

    def __init__(
        self,
        fetcher: SinglePassFetcher = urllib_single_pass_fetch,
        prefer_crawlberg: bool = True,
        now_fn: Callable[[], str] | None = None,
    ) -> None:
        self.fetcher = fetcher
        self.prefer_crawlberg = prefer_crawlberg
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc).isoformat())
        self._robots_cache: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._robots_transport_errors: dict[str, str] = {}

    def _is_allowed_by_robots(self, url: str) -> bool:
        parsed = urllib.parse.urlsplit(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in self._robots_cache and origin not in self._robots_transport_errors:
            rob_res = self.fetcher(f"{origin}/robots.txt")
            if rob_res.status == 200:
                rp = urllib.robotparser.RobotFileParser()
                rp.parse(rob_res.body.decode("utf-8", errors="replace").splitlines())
                self._robots_cache[origin] = rp
            elif rob_res.status == 404:
                self._robots_cache[origin] = None
            elif rob_res.status is None:
                # Transport/DNS failure: still fail-closed (do not fetch target), but record
                # as transport error rather than false-positive ROBOTS_DISALLOWED
                self._robots_transport_errors[origin] = rob_res.error or "DNS/transport error"
                return False
            else:
                # Conservative: if robots.txt returns 401/403, treat automated fetch as disallowed
                rp_deny = urllib.robotparser.RobotFileParser()
                rp_deny.parse(["User-agent: *", "Disallow: /"])
                self._robots_cache[origin] = rp_deny

        if origin in self._robots_transport_errors:
            return False
        rp_cached = self._robots_cache[origin]
        return True if rp_cached is None else rp_cached.can_fetch(USER_AGENT, url)

    def snapshot_from_markdown(
        self,
        markdown_body: str,
        source_url: str,
        source_id: str,
        authority_tier: AuthorityTier,
        jurisdiction_iso: str | None = None,
        pub_date: str | None = None,
        title: str | None = None,
        raw_html_for_links: str | None = None,
    ) -> FrozenMarkdownSnapshot:
        canonical_md = markdown_body.replace("\r\n", "\n").strip()
        sha256 = hashlib.sha256(canonical_md.encode("utf-8")).hexdigest()
        headings = extract_markdown_headings(canonical_md)
        resolved_title = title or (headings[0].lstrip("# ").strip() if headings else None)
        pdfs = extract_outbound_pdf_urls(canonical_md, source_url, raw_html_text=raw_html_for_links)
        return FrozenMarkdownSnapshot(
            snapshot_sha256=sha256,
            source_url=source_url,
            source_id=source_id,
            jurisdiction_iso=jurisdiction_iso,
            authority_tier=authority_tier,
            pub_date=pub_date,
            fetched_at=self._now_fn(),
            title=resolved_title,
            markdown_body=canonical_md,
            headings=headings,
            outbound_pdf_urls=pdfs,
            http_status=200,
            robots_disallowed=False,
        )

    def fetch_and_snapshot(
        self,
        url: str,
        source_id: str,
        authority_tier: AuthorityTier,
        jurisdiction_iso: str | None = None,
        pub_date: str | None = None,
    ) -> FrozenMarkdownSnapshot:
        """Fetch `url` single-pass (checking `robots.txt`) and produce a `FrozenMarkdownSnapshot`."""
        now_iso = self._now_fn()

        try:
            url = validate_http_url(url, allow_private_hosts=False, resolve_dns=False)
        except SecurityViolationError as exc:
            sec_sha = hashlib.sha256(f"SECURITY_BLOCKED:{url}".encode("utf-8")).hexdigest()
            return FrozenMarkdownSnapshot(
                snapshot_sha256=sec_sha,
                source_url=url,
                source_id=source_id,
                jurisdiction_iso=jurisdiction_iso,
                authority_tier=authority_tier,
                pub_date=pub_date,
                fetched_at=now_iso,
                title=None,
                markdown_body="",
                headings=(),
                outbound_pdf_urls=(),
                http_status=None,
                robots_disallowed=False,
                fetch_error=f"SecurityViolationError: {exc}",
            )

        # 1. Optional native `crawlberg` Rust engine when installed (retry_count=0 per UD-012)
        is_pdf = (urllib.parse.urlsplit(url).path or "").lower().endswith(".pdf")
        if self.prefer_crawlberg and not is_pdf:
            try:
                import crawlberg  # type: ignore[import-not-found]

                cfg = crawlberg.CrawlConfig(respect_robots_txt=True, retry_count=0)
                engine = crawlberg.create_engine(cfg)
                res = asyncio.run(crawlberg.scrape(engine, url))
                md = (res.markdown or "").strip()
                title = getattr(getattr(res, "metadata", None), "title", None)
                return self.snapshot_from_markdown(
                    markdown_body=md,
                    source_url=url,
                    source_id=source_id,
                    authority_tier=authority_tier,
                    jurisdiction_iso=jurisdiction_iso,
                    pub_date=pub_date,
                    title=title,
                )
            except ImportError:
                pass

        # 2. Single-pass `robots.txt` check + `kreuzberg` Rust conversion
        if not self._is_allowed_by_robots(url):
            parsed_u = urllib.parse.urlsplit(url)
            origin = f"{parsed_u.scheme}://{parsed_u.netloc}"
            transport_err = self._robots_transport_errors.get(origin)
            if transport_err is not None:
                t_sha = hashlib.sha256(f"TRANSPORT_ERR:{url}".encode("utf-8")).hexdigest()
                return FrozenMarkdownSnapshot(
                    snapshot_sha256=t_sha,
                    source_url=url,
                    source_id=source_id,
                    jurisdiction_iso=jurisdiction_iso,
                    authority_tier=authority_tier,
                    pub_date=pub_date,
                    fetched_at=now_iso,
                    title=None,
                    markdown_body="",
                    headings=(),
                    outbound_pdf_urls=(),
                    http_status=None,
                    robots_disallowed=False,
                    fetch_error=f"robots.txt unreachable: {transport_err}",
                )
            empty_sha = hashlib.sha256(f"ROBOTS_DISALLOWED:{url}".encode("utf-8")).hexdigest()
            return FrozenMarkdownSnapshot(
                snapshot_sha256=empty_sha,
                source_url=url,
                source_id=source_id,
                jurisdiction_iso=jurisdiction_iso,
                authority_tier=authority_tier,
                pub_date=pub_date,
                fetched_at=now_iso,
                title=None,
                markdown_body="",
                headings=(),
                outbound_pdf_urls=(),
                http_status=None,
                robots_disallowed=True,
                fetch_error="Blocked by robots.txt policy",
            )

        res = self.fetcher(url)
        if res.status != 200 or not res.body:
            err_sha = hashlib.sha256(f"FETCH_ERR:{url}:{res.status}".encode("utf-8")).hexdigest()
            return FrozenMarkdownSnapshot(
                snapshot_sha256=err_sha,
                source_url=url,
                source_id=source_id,
                jurisdiction_iso=jurisdiction_iso,
                authority_tier=authority_tier,
                pub_date=pub_date,
                fetched_at=now_iso,
                title=None,
                markdown_body="",
                headings=(),
                outbound_pdf_urls=(),
                http_status=res.status,
                robots_disallowed=False,
                fetch_error=res.error or f"HTTP {res.status}",
            )

        mime = "application/pdf" if (is_pdf or res.body.startswith(b"%PDF")) else "text/html"
        raw_html_str = (
            res.body.decode("utf-8", errors="replace") if mime == "text/html" else None
        )
        md_text = convert_bytes_to_markdown(res.body, mime_type=mime)
        return self.snapshot_from_markdown(
            markdown_body=md_text,
            source_url=res.final_url,
            source_id=source_id,
            authority_tier=authority_tier,
            jurisdiction_iso=jurisdiction_iso,
            pub_date=pub_date,
            raw_html_for_links=raw_html_str,
        )
