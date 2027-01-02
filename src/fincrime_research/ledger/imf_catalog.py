"""
Deterministic IMF Article IV (`IMF-A4`) & Financial Sector Assessment Program / Basel Core
Principles (`IMF-FSAP-BCP`) Country Evaluation Cataloger (`UD-003`, `UD-026`, Milestone M13).

Bypasses `elibrary.imf.org`'s 4-route SPA shell XML sitemap cleanly (`UD-009`, `UD-012`) by
harvesting official IMF Staff Country Reports bibliographic metadata (`ISSN 1934-7685`,
`DOI prefix 10.5089`) from the Crossref REST API
(`https://api.crossref.org/journals/1934-7685/works`, dedicated to the public domain under CC0 1.0).

Capabilities:
  1. Classifies root IMF Staff Country Reports (`10.5089/*.002`) into:
     - `IMF-A4`: `ARTICLE_IV_STAFF_REPORT` (excluding standalone `Selected Issues` papers)
     - `IMF-FSAP-BCP`: `BCP_ASSESSMENT` (Basel Core Principles DAR/ROSC),
       `FSAP_AML_INTEGRITY` (AML/CFT & Financial Integrity Technical Notes),
       `FSSA` (Financial System Stability Assessments), and
       `FSAP_SUPERVISION_TN` (FSAP Banking, Regulation, Cyber & Governance Technical Notes).
  2. Resolves IMF sovereign and constituent territory titles (including `China—Hong Kong SAR -> HK`,
     `China—Macao SAR -> MO`, `Kingdom of the Netherlands—Aruba -> AW`, `West Bank and Gaza -> PS`)
     deterministically to ISO 3166-1 / `EU` codes.
  3. Computes chronological supersession chains (`is_superseded`, `supersedes_report_id`) per
     `(jurisdiction_iso2, report_kind)` so complementary deliverables within the same FSAP cycle
     (e.g. an FSSA + Basel Core Principles DAR + AML/CFT Technical Note) all remain active while
     superseding earlier assessment cycles.
  4. Registers canonical `elibrary.imf.org` report landing URLs (`robots.txt`-allowed) and
     `www.imf.org/en/Countries/<ISO3>` country consultation hubs into `AuthorityLedgerStore`.
  5. Persists per-jurisdiction structured Markdown snapshots (`T1 · GLOBAL_MULTILATERAL`) and
     supports offline full-text IMF PDF/Markdown report ingestion into `LiveEvidenceStore`.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Sequence

from fincrime_research.ledger.harvester import SinglePassFetcher, urllib_single_pass_fetch
from fincrime_research.ledger.iso_matcher import (
    ISO2_TO_ISO3,
    resolve_country_label_to_iso,
    resolve_jurisdiction_codes,
)
from fincrime_research.ledger.store import AuthorityLedgerStore
from fincrime_research.models import AuthorityTier, CatalogUrlEntry

if TYPE_CHECKING:
    from fincrime_research.ingestion.live_store import LiveEvidenceStore

CROSSREF_IMF_COUNTRY_REPORTS_API_URL = "https://api.crossref.org/journals/1934-7685/works"

_NON_ISO_MONETARY_UNIONS: tuple[str, ...] = (
    "eastern caribbean currency union",
    "eccu",
    "central african economic and monetary community",
    "cemac",
    "west african economic and monetary union",
    "waemu",
    "gulf cooperation council",
)

_REPORT_NO_URL_RE = re.compile(r"/journals/002/(\d{4})/(\d{1,4})/", re.IGNORECASE)
_CONSULTATION_YEAR_RE = re.compile(r"\b(20\d{2})\s+Article\s+IV\b", re.IGNORECASE)


@dataclass(frozen=True)
class ImfCountryReportRecord:
    """Single IMF Staff Country Report (`IMF-A4` or `IMF-FSAP-BCP`) metadata & CC0 abstract record."""

    report_id: str
    source_id: str  # IMF-A4 | IMF-FSAP-BCP
    jurisdiction_iso2: str
    country_name: str
    report_kind: str  # ARTICLE_IV_STAFF_REPORT | BCP_ASSESSMENT | FSAP_AML_INTEGRITY | FSSA | FSAP_SUPERVISION_TN
    report_number: str  # e.g. '2024/234' or '2026'
    pub_date: str
    pub_year: int
    doi: str
    canonical_url: str
    title: str
    is_superseded: bool = False
    supersedes_report_id: str | None = None
    abstract: str = ""


def _clean_jats_abstract(raw_abstract: object) -> str:
    """Strip JATS/HTML markup from Crossref CC0-1.0 `<jats:p>` abstract fields cleanly."""
    if not raw_abstract or not isinstance(raw_abstract, str):
        return ""
    unescaped = html.unescape(raw_abstract)
    no_tags = re.sub(r"<[^>]+>", " ", unescaped)
    cleaned = re.sub(r"\s+", " ", no_tags).strip()
    # Strip leading 'Abstract' label if present
    cleaned = re.sub(r"^Abstract[:\s-]+", "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned


def _extract_pub_date(item: dict) -> tuple[str, int]:
    for field in ("published", "published-online", "published-print", "issued"):
        node = item.get(field)
        if isinstance(node, dict):
            parts = (node.get("date-parts") or [[]])[0]
            if parts and isinstance(parts[0], int):
                yr = parts[0]
                mo = int(parts[1]) if len(parts) >= 2 and isinstance(parts[1], int) else 1
                dy = int(parts[2]) if len(parts) >= 3 and isinstance(parts[2], int) else 1
                return (f"{yr:04d}-{mo:02d}-{dy:02d}", yr)
    yr_now = datetime.now(timezone.utc).year
    return (f"{yr_now:04d}-01-01", yr_now)


def _extract_canonical_elibrary_url(item: dict, iso2: str, doi: str) -> tuple[str, str]:
    """
    Extract clean `elibrary.imf.org` landing URL (stripping `?cid=...` query parameters)
    and official IMF Country Report Number (`YYYY/NNN`) when present.
    """
    res = item.get("resource")
    raw_url = ""
    if isinstance(res, dict):
        prim = res.get("primary")
        if isinstance(prim, dict):
            raw_url = str(prim.get("URL") or "").strip()

    report_no = ""
    if raw_url:
        parsed = urllib.parse.urlsplit(raw_url)
        clean_url = urllib.parse.urlunsplit((parsed.scheme or "https", parsed.netloc, parsed.path, "", ""))
        clean_url = clean_url.replace("/downloadpdf/", "/view/")
        m = _REPORT_NO_URL_RE.search(parsed.path)
        if m:
            report_no = f"{m.group(1)}/{int(m.group(2)):03d}"
        if "elibrary.imf.org" in parsed.netloc.lower() or "imf.org" in parsed.netloc.lower():
            return (clean_url, report_no)

    iso3 = ISO2_TO_ISO3.get(iso2, iso2)
    doi_slug = doi.split("/", 1)[-1]
    return (f"https://www.imf.org/en/Countries/{iso3}#{doi_slug}", report_no)


def _resolve_imf_country_and_descriptor(item: dict) -> tuple[str, str, str] | None:
    """
    Split Crossref `ISSN 1934-7685` `title` / `subtitle` into `(iso2, country_display, descriptor)`.
    """
    title_main = " ".join(str(x) for x in (item.get("title") or []) if x).strip()
    subtitle = " ".join(str(x) for x in (item.get("subtitle") or []) if x).strip()
    if not title_main:
        return None

    if subtitle:
        country_raw = title_main
        descriptor = subtitle
    elif ":" in title_main:
        country_raw, descriptor = [p.strip() for p in title_main.split(":", 1)]
    else:
        return None

    country_clean = re.sub(r"\s+", " ", country_raw).strip(" :;-–—")
    if not country_clean or not descriptor:
        return None

    low_country = country_clean.lower()
    if any(union in low_country for union in _NON_ISO_MONETARY_UNIONS):
        return None

    iso2: str | None = None
    # Check constituent territory suffix on en-dash / em-dash titles (e.g. 'China—Hong Kong SAR', 'Netherlands–Aruba')
    for sep in ("—", "–"):
        if sep in country_clean:
            full_iso = resolve_country_label_to_iso(country_clean)
            rhs = country_clean.split(sep, 1)[1].strip()
            rhs_iso = resolve_country_label_to_iso(rhs)
            if rhs_iso and rhs_iso != full_iso:
                iso2 = rhs_iso
            else:
                iso2 = full_iso
            break

    if iso2 is None:
        iso2 = resolve_country_label_to_iso(country_clean)
    if not iso2:
        return None

    return (iso2, country_clean, re.sub(r"\s+", " ", descriptor).strip())


def _classify_imf_country_report(descriptor: str) -> tuple[str, str] | None:
    """
    Classify an IMF Staff Country Report subtitle into `(source_id, report_kind)` or `None`.
    """
    low = descriptor.lower()

    # 1. Basel Core Principles Detailed Assessment / DAR / ROSC (`IMF-FSAP-BCP`)
    if "basel core principles" in low or "core principles for effective banking supervision" in low:
        return ("IMF-FSAP-BCP", "BCP_ASSESSMENT")

    # 2. FSAP / Technical Note on AML/CFT & Financial Integrity (`IMF-FSAP-BCP`)
    is_fsap_context = (
        "financial sector assessment program" in low
        or "fsap" in low
        or "financial system stability" in low
        or "detailed assessment" in low
        or "observance of standards and codes" in low
    )
    has_aml_integrity = any(
        kw in low
        for kw in (
            "anti-money laundering",
            "anti–money laundering",
            "aml/cft",
            "combating the financing of terrorism",
            "financial integrity",
        )
    )
    if has_aml_integrity and (is_fsap_context or "technical note" in low):
        return ("IMF-FSAP-BCP", "FSAP_AML_INTEGRITY")

    # 3. Financial System Stability Assessment (`IMF-FSAP-BCP`)
    if "financial system stability assessment" in low:
        return ("IMF-FSAP-BCP", "FSSA")

    # 4. FSAP Banking / Prudential / Cyber / FinTech Supervision Technical Notes (`IMF-FSAP-BCP`)
    if "financial sector assessment program" in low and any(
        kw in low
        for kw in (
            "banking supervision",
            "regulation and supervision",
            "financial supervision",
            "supervisory",
            "cyber risk",
            "fintech",
            "crypto",
            "governance",
        )
    ):
        return ("IMF-FSAP-BCP", "FSAP_SUPERVISION_TN")

    # 5. Article IV Consultation Staff Reports (`IMF-A4`)
    if "article iv" in low:
        # Exclude standalone background 'Selected Issues' papers when not paired with Staff Report
        if "selected issues" in low and "staff report" not in low:
            return None
        # Exclude brief standalone press-release-only notices lacking a Staff Report
        if "press release" in low and "staff report" not in low and "consultation" not in low:
            return None
        return ("IMF-A4", "ARTICLE_IV_STAFF_REPORT")

    return None


def reconcile_imf_supersession(
    records: Sequence[ImfCountryReportRecord],
    *,
    max_a4_vintages_per_country: int | None = None,
) -> list[ImfCountryReportRecord]:
    """
    Compute deterministic chronological supersession chains per `(jurisdiction_iso2, report_kind)`.

    Rules:
      - Within each `(jurisdiction_iso2, report_kind)`, sort chronologically by
        `(pub_date, report_number, doi)`.
      - The newest evaluation in that track is marked active (`is_superseded = False`) and points
        `supersedes_report_id` to its immediate predecessor.
      - All earlier evaluations in that track are marked `is_superseded = True` (each pointing to
        its immediate predecessor).
      - When `max_a4_vintages_per_country` is specified (e.g. `3` for committed seed snapshots),
        retains the `N` newest `IMF-A4` consultations per jurisdiction and clears
        `supersedes_report_id` on the oldest retained vintage so no dangling IDs exist.
    """
    by_track: dict[tuple[str, str], list[ImfCountryReportRecord]] = defaultdict(list)
    for rec in records:
        by_track[(rec.jurisdiction_iso2, rec.report_kind)].append(rec)

    reconciled: list[ImfCountryReportRecord] = []

    for (iso2, r_kind), group in sorted(by_track.items()):
        ordered = sorted(group, key=lambda r: (r.pub_date, r.report_number, r.doi))
        if (
            r_kind == "ARTICLE_IV_STAFF_REPORT"
            and max_a4_vintages_per_country is not None
            and max_a4_vintages_per_country > 0
            and len(ordered) > max_a4_vintages_per_country
        ):
            ordered = ordered[-max_a4_vintages_per_country:]

        last_idx = len(ordered) - 1
        for idx, rec in enumerate(ordered):
            prev_id = ordered[idx - 1].report_id if idx > 0 else None
            reconciled.append(
                ImfCountryReportRecord(
                    report_id=rec.report_id,
                    source_id=rec.source_id,
                    jurisdiction_iso2=iso2,
                    country_name=rec.country_name,
                    report_kind=r_kind,
                    report_number=rec.report_number,
                    pub_date=rec.pub_date,
                    pub_year=rec.pub_year,
                    doi=rec.doi,
                    canonical_url=rec.canonical_url,
                    title=rec.title,
                    is_superseded=(idx < last_idx),
                    supersedes_report_id=prev_id,
                    abstract=rec.abstract if idx == last_idx else "",
                )
            )

    return sorted(
        reconciled,
        key=lambda r: (r.jurisdiction_iso2, r.source_id, r.report_kind, r.pub_date, r.doi),
    )


def parse_imf_crossref_items(
    items: Iterable[dict],
    *,
    max_a4_vintages_per_country: int | None = None,
) -> list[ImfCountryReportRecord]:
    """
    Deterministically filter and normalize Crossref `ISSN 1934-7685` JSON items into reconciled
    `ImfCountryReportRecord` objects across `IMF-A4` and `IMF-FSAP-BCP`.
    """
    raw_by_doi: dict[str, ImfCountryReportRecord] = {}

    for it in items:
        if not isinstance(it, dict):
            continue
        doi = str(it.get("DOI") or "").strip()
        doi_low = doi.lower()
        if not doi_low.startswith("10.5089/") or not doi_low.endswith(".002"):
            # Skip sub-article fragments (*.002.a001) and non-Country-Report series
            continue

        resolved = _resolve_imf_country_and_descriptor(it)
        if resolved is None:
            continue
        iso2, country_display, descriptor = resolved

        classified = _classify_imf_country_report(descriptor)
        if classified is None:
            continue
        source_id, report_kind = classified

        pub_date, pub_year = _extract_pub_date(it)
        canonical_url, report_no = _extract_canonical_elibrary_url(it, iso2, doi)
        if not report_no:
            ym = _CONSULTATION_YEAR_RE.search(descriptor)
            report_no = ym.group(1) if ym else str(pub_year)

        doi_slug = doi.split("/", 1)[1]
        full_title = f"{country_display}: {descriptor}"
        report_id = f"{source_id}:{iso2}:{report_kind}:{pub_year}:{doi_slug}"

        raw_by_doi[doi_low] = ImfCountryReportRecord(
            report_id=report_id,
            source_id=source_id,
            jurisdiction_iso2=iso2,
            country_name=country_display,
            report_kind=report_kind,
            report_number=report_no,
            pub_date=pub_date,
            pub_year=pub_year,
            doi=doi,
            canonical_url=canonical_url,
            title=full_title,
            abstract=_clean_jats_abstract(it.get("abstract")),
        )

    return reconcile_imf_supersession(
        list(raw_by_doi.values()),
        max_a4_vintages_per_country=max_a4_vintages_per_country,
    )


def fetch_imf_crossref_catalog(
    *,
    from_pub_date: str = "2015-01-01",
    rows_per_page: int = 1000,
    max_pages: int = 12,
    max_a4_vintages_per_country: int | None = 3,
    fetcher: SinglePassFetcher | None = None,
) -> list[ImfCountryReportRecord]:
    """
    Single-pass cursor-paginated harvest of IMF Staff Country Reports (`ISSN 1934-7685`,
    `DOI prefix 10.5089`) from Crossref's CC0-1.0 REST API.
    """
    active_fetcher: SinglePassFetcher = fetcher or (
        lambda u: urllib_single_pass_fetch(u, timeout_sec=45, max_bytes=15_000_000)
    )
    merged_items: dict[str, dict] = {}
    cursor = "*"

    for _ in range(max_pages):
        cur_enc = urllib.parse.quote(cursor, safe="")
        url = (
            f"{CROSSREF_IMF_COUNTRY_REPORTS_API_URL}"
            f"?filter=from-pub-date:{urllib.parse.quote(from_pub_date)}"
            f"&rows={rows_per_page}"
            f"&cursor={cur_enc}"
            f"&select=DOI,type,title,subtitle,abstract,published,published-online,published-print,resource"
        )
        res = active_fetcher(url)
        if res.status != 200 or not res.body:
            raise RuntimeError(
                f"Crossref IMF ISSN 1934-7685 harvest failed at cursor={cursor!r}: {res.error or res.status}"
            )
        payload = json.loads(res.body.decode("utf-8"))
        msg = payload.get("message") or {}
        items = msg.get("items") or []
        if not items:
            break

        for item in items:
            doi = str(item.get("DOI") or "").strip().lower()
            if doi:
                merged_items[doi] = item

        next_cursor = str(msg.get("next-cursor") or "").strip()
        if len(items) < rows_per_page or not next_cursor or next_cursor == cursor:
            break
        cursor = next_cursor

    return parse_imf_crossref_items(
        merged_items.values(),
        max_a4_vintages_per_country=max_a4_vintages_per_country,
    )


def save_imf_snapshot_json(
    records: Sequence[ImfCountryReportRecord],
    output_path: Path | str,
) -> None:
    """Serialize CC0-1.0 Crossref-derived IMF Article IV & FSAP/BCP catalog JSON."""
    path = Path(output_path)
    jurisdictions = sorted({r.jurisdiction_iso2 for r in records})
    a4_count = sum(1 for r in records if r.source_id == "IMF-A4")
    fsap_count = sum(1 for r in records if r.source_id == "IMF-FSAP-BCP")
    payload = {
        "sources": ["IMF-A4", "IMF-FSAP-BCP"],
        "license": "CC0-1.0 (Crossref Bibliographic Metadata — ISSN 1934-7685 / DOI prefix 10.5089)",
        "api_source": CROSSREF_IMF_COUNTRY_REPORTS_API_URL,
        "generated_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "jurisdiction_count": len(jurisdictions),
        "article_iv_count": a4_count,
        "fsap_bcp_count": fsap_count,
        "report_count": len(records),
        "jurisdictions": jurisdictions,
        "reports": [asdict(r) for r in records],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_imf_snapshot_json(snapshot_path: Path | str) -> list[ImfCountryReportRecord]:
    """Load `ImfCountryReportRecord` entries from `data/seeders/imf_country_reports.json`."""
    payload = json.loads(Path(snapshot_path).read_text(encoding="utf-8"))
    raw_list = payload.get("reports") or []
    return [ImfCountryReportRecord(**item) for item in raw_list]


def register_imf_catalog_in_store(
    ledger: AuthorityLedgerStore,
    records: Sequence[ImfCountryReportRecord],
) -> int:
    """
    Register canonical `elibrary.imf.org` report URLs (`IMF-A4` and `IMF-FSAP-BCP`) plus
    deterministic `www.imf.org/en/Countries/<ISO3>` country consultation hubs into `ledger_url_catalog`.
    """
    entries_by_url: dict[str, CatalogUrlEntry] = {}

    for rec in records:
        entries_by_url[rec.canonical_url] = CatalogUrlEntry(
            url=rec.canonical_url,
            source_id=rec.source_id,
            primary_iso=rec.jurisdiction_iso2,
            jurisdictions=(rec.jurisdiction_iso2,),
            detected_year=rec.pub_year,
            lastmod=rec.pub_date,
            content_type="REPORT_LANDING",
        )
        iso3 = ISO2_TO_ISO3.get(rec.jurisdiction_iso2)
        if iso3:
            hub_url = f"https://www.imf.org/en/Countries/{iso3}"
            if hub_url not in entries_by_url:
                entries_by_url[hub_url] = CatalogUrlEntry(
                    url=hub_url,
                    source_id="IMF-A4",
                    primary_iso=rec.jurisdiction_iso2,
                    jurisdictions=(rec.jurisdiction_iso2,),
                    detected_year=rec.pub_year,
                    lastmod=rec.pub_date,
                    content_type="HTML",
                )

    return ledger.upsert_catalog_urls(list(entries_by_url.values()))


def seed_imf_snapshot(
    ledger: AuthorityLedgerStore,
    snapshot_path: Path | str,
) -> int:
    """Seed `AuthorityLedgerStore` directly from `data/seeders/imf_country_reports.json`."""
    records = load_imf_snapshot_json(snapshot_path)
    return register_imf_catalog_in_store(ledger, records)


def ingest_imf_catalog_snapshots(
    live_store: LiveEvidenceStore,
    records: Sequence[ImfCountryReportRecord],
) -> tuple[int, int]:
    """
    Persist per-jurisdiction structured Markdown snapshots for `IMF-A4` and `IMF-FSAP-BCP`
    (`T1 · GLOBAL_MULTILATERAL`) into `LiveEvidenceStore`.

    Returns `(snapshots_ingested, slices_saved)`.
    """
    from fincrime_research.ingestion.extractor import CrawlbergKreuzbergExtractor
    from fincrime_research.ingestion.us_nexus import slice_us_nexus_snapshot

    a4_by_iso: dict[str, list[ImfCountryReportRecord]] = defaultdict(list)
    fsap_by_iso: dict[str, list[ImfCountryReportRecord]] = defaultdict(list)

    for rec in records:
        if rec.source_id == "IMF-A4":
            a4_by_iso[rec.jurisdiction_iso2].append(rec)
        elif rec.source_id == "IMF-FSAP-BCP":
            fsap_by_iso[rec.jurisdiction_iso2].append(rec)

    extractor = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)
    snap_count = 0
    slice_count = 0

    # 1. IMF-A4 per-jurisdiction Article IV Consultation Staff Report posture
    for iso2, c_recs in sorted(a4_by_iso.items()):
        active = [r for r in c_recs if not r.is_superseded]
        superseded = [r for r in c_recs if r.is_superseded]
        if not active:
            continue

        latest = max(active, key=lambda r: (r.pub_date, r.report_number))
        sup_note = (
            f"superseding {len(superseded)} prior Article IV consultation cycle(s) "
            f"(most recently IMF Country Report {superseded[-1].report_number} dated {superseded[-1].pub_date})"
            if superseded
            else "active baseline IMF Article IV bilateral surveillance cycle in catalog"
        )
        lines = [
            f"# IMF Article IV Bilateral Surveillance Profile — {latest.country_name} ({iso2})",
            "",
            f"## Active IMF Article IV Consultation Staff Report (IMF Country Report {latest.report_number})",
            "",
            (
                f"{latest.country_name} ({iso2}) has an active IMF Article IV Staff Report on record: "
                f"'{latest.title}' (IMF Country Report {latest.report_number}, published {latest.pub_date}, "
                f"DOI {latest.doi}), {sup_note}."
            ),
            "",
            "| IMF Report | Report Track | Publication Date | Status | Official DOI | Title |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for r in sorted(c_recs, key=lambda x: (x.pub_date, x.report_number), reverse=True):
            status_lbl = "ACTIVE" if not r.is_superseded else "SUPERSEDED"
            lines.append(
                f"| {r.report_number} | {r.report_kind} | {r.pub_date} | {status_lbl} | {r.doi} | {r.title} |"
            )

        snap = extractor.snapshot_from_markdown(
            markdown_body="\n".join(lines),
            source_url=f"{latest.canonical_url}#catalog-profile",
            source_id="IMF-A4",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso=iso2,
            pub_date=latest.pub_date,
        )
        saved = live_store.save_snapshot_and_slices(
            snap,
            slice_us_nexus_snapshot(snap),
            auto_tag_text_jurisdictions=False,
        )
        snap_count += 1
        slice_count += len(saved)

        for r_act in active:
            if len(r_act.abstract) >= 60:
                abs_lines = [
                    f"# {r_act.title} (IMF Country Report {r_act.report_number})",
                    "",
                    f"## IMF Article IV Staff Report Executive Summary ({r_act.pub_date}, DOI {r_act.doi})",
                    "",
                    r_act.abstract,
                ]
                abs_snap = extractor.snapshot_from_markdown(
                    markdown_body="\n".join(abs_lines),
                    source_url=f"{r_act.canonical_url}#crossref-abstract",
                    source_id="IMF-A4",
                    authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                    jurisdiction_iso=iso2,
                    pub_date=r_act.pub_date,
                )
                abs_saved = live_store.save_snapshot_and_slices(
                    abs_snap,
                    slice_us_nexus_snapshot(abs_snap),
                    auto_tag_text_jurisdictions=False,
                )
                snap_count += 1
                slice_count += len(abs_saved)

    # 2. IMF-FSAP-BCP per-jurisdiction FSAP, FSSA, Basel Core Principles & Financial Integrity posture
    kind_labels = {
        "BCP_ASSESSMENT": "Basel Core Principles (BCP) DAR/ROSC",
        "FSAP_AML_INTEGRITY": "FSAP AML/CFT & Financial Integrity Technical Note",
        "FSSA": "Financial System Stability Assessment (FSSA)",
        "FSAP_SUPERVISION_TN": "FSAP Prudential / Cyber Supervision Technical Note",
    }
    for iso2, c_recs in sorted(fsap_by_iso.items()):
        active = sorted(
            [r for r in c_recs if not r.is_superseded],
            key=lambda r: (r.pub_date, r.report_number),
            reverse=True,
        )
        superseded = [r for r in c_recs if r.is_superseded]
        if not active:
            continue

        latest = active[0]
        active_tracks = ", ".join(
            f"{kind_labels.get(r.report_kind, r.report_kind)} (IMF Country Report {r.report_number}, {r.pub_date})"
            for r in active
        )
        bcp_recs = [r for r in active if r.report_kind == "BCP_ASSESSMENT"]
        aml_recs = [r for r in active if r.report_kind == "FSAP_AML_INTEGRITY"]
        bcp_clause = (
            f" Active Basel Core Principles assessment: '{bcp_recs[0].title}' (Report {bcp_recs[0].report_number}, DOI {bcp_recs[0].doi})."
            if bcp_recs
            else ""
        )
        aml_clause = (
            f" Active FSAP AML/CFT & Financial Integrity evaluation: '{aml_recs[0].title}' (Report {aml_recs[0].report_number}, DOI {aml_recs[0].doi})."
            if aml_recs
            else ""
        )
        sup_clause = (
            f" Supersedes {len(superseded)} earlier FSAP/BCP evaluation report(s)."
            if superseded
            else ""
        )

        lines = [
            f"# IMF Financial Sector Assessment Program (FSAP & BCP) Profile — {latest.country_name} ({iso2})",
            "",
            f"## Active IMF FSAP, FSSA & Basel Core Principles Supervisory Posture ({latest.pub_date[:4]})",
            "",
            (
                f"{latest.country_name} ({iso2}) holds {len(active)} active IMF Financial Sector Assessment "
                f"Program (FSAP) / Basel Core Principles supervisory deliverable(s) through {latest.pub_date}: "
                f"{active_tracks}.{bcp_clause}{aml_clause}{sup_clause}"
            ),
            "",
            "| IMF Report | Assessment Deliverable | Publication Date | Status | Official DOI | Title |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for r in sorted(c_recs, key=lambda x: (x.pub_date, x.report_number), reverse=True):
            status_lbl = "ACTIVE" if not r.is_superseded else "SUPERSEDED"
            lines.append(
                f"| {r.report_number} | {kind_labels.get(r.report_kind, r.report_kind)} | "
                f"{r.pub_date} | {status_lbl} | {r.doi} | {r.title} |"
            )

        snap = extractor.snapshot_from_markdown(
            markdown_body="\n".join(lines),
            source_url=f"{latest.canonical_url}#catalog-profile",
            source_id="IMF-FSAP-BCP",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso=iso2,
            pub_date=latest.pub_date,
        )
        saved = live_store.save_snapshot_and_slices(
            snap,
            slice_us_nexus_snapshot(snap),
            auto_tag_text_jurisdictions=False,
        )
        snap_count += 1
        slice_count += len(saved)

        for r_act in active:
            if len(r_act.abstract) >= 60:
                deliverable_lbl = kind_labels.get(r_act.report_kind, r_act.report_kind)
                abs_lines = [
                    f"# {r_act.title} — {deliverable_lbl} (IMF Country Report {r_act.report_number})",
                    "",
                    f"## IMF Financial Sector Assessment Program (FSAP) Executive Summary ({r_act.pub_date}, DOI {r_act.doi})",
                    "",
                    r_act.abstract,
                ]
                abs_snap = extractor.snapshot_from_markdown(
                    markdown_body="\n".join(abs_lines),
                    source_url=f"{r_act.canonical_url}#crossref-abstract",
                    source_id="IMF-FSAP-BCP",
                    authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                    jurisdiction_iso=iso2,
                    pub_date=r_act.pub_date,
                )
                abs_saved = live_store.save_snapshot_and_slices(
                    abs_snap,
                    slice_us_nexus_snapshot(abs_snap),
                    auto_tag_text_jurisdictions=False,
                )
                snap_count += 1
                slice_count += len(abs_saved)

    return snap_count, slice_count


def ingest_imf_report_file(
    live_store: LiveEvidenceStore,
    file_path: Path | str,
    *,
    jurisdiction_code_or_name: str,
    source_id: str = "IMF-FSAP-BCP",
    report_label: str = "IMF FSAP / Article IV Staff Report",
    pub_date: str,
    canonical_url: str = "https://elibrary.imf.org/view/journals/002/002-overview.xml",
) -> int:
    """
    Ingest a full user-downloaded IMF Article IV (`IMF-A4`) or FSAP/FSSA/Basel Core Principles
    (`IMF-FSAP-BCP`) PDF or Markdown report into `LiveEvidenceStore` via `CrawlbergKreuzbergExtractor`
    + FSM heading/table slicing.
    """
    from fincrime_research.ingestion.extractor import CrawlbergKreuzbergExtractor
    from fincrime_research.ingestion.us_nexus import slice_us_nexus_snapshot

    if source_id not in ("IMF-A4", "IMF-FSAP-BCP"):
        raise ValueError(f"Unsupported IMF source_id {source_id!r}; expected 'IMF-A4' or 'IMF-FSAP-BCP'.")

    iso2, _, _ = resolve_jurisdiction_codes(jurisdiction_code_or_name)
    path = Path(file_path)
    extractor = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)

    if path.suffix.lower() in {".md", ".markdown", ".txt"}:
        md_body = path.read_text(encoding="utf-8")
    else:
        raw = path.read_bytes()
        mime = "application/pdf" if path.suffix.lower() == ".pdf" else "text/html"
        md_body = extractor.bytes_to_markdown(raw, mime_type=mime)

    prefixed = f"# {report_label} — {iso2} ({pub_date})\n\n{md_body}"
    snap = extractor.snapshot_from_markdown(
        markdown_body=prefixed,
        source_url=canonical_url,
        source_id=source_id,
        authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        jurisdiction_iso=iso2,
        pub_date=pub_date,
    )
    saved = live_store.save_snapshot_and_slices(
        snap,
        slice_us_nexus_snapshot(snap),
        auto_tag_text_jurisdictions=False,
    )
    return len(saved)
