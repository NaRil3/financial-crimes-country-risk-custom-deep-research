"""
Deterministic OECD Working Group on Bribery (`OECD-WGB`) Phase 1–4 Country Evaluation Cataloger
(`UD-010`, `UD-022`, `LD-017`, Milestone M9).

Bypasses `www.oecd.org`'s CDN `HTTP 403` cleanly (`UD-009`, `UD-012`) by harvesting official
OECD Publishing bibliographic metadata (`DOI prefix 10.1787`) from the Crossref REST API
(`https://api.crossref.org/prefixes/10.1787/works`, dedicated to the public domain under CC0 1.0).

Capabilities:
  1. Parses Phase 1, Phase 1bis, Phase 2, Phase 2bis, Phase 3, Phase 3bis, Phase 4, Phase 4bis,
     Follow-Up, and Addendum evaluations across all 46 Anti-Bribery Convention Parties.
  2. Reconciles chronological phase supersession (`Phase 1 -> Phase 2 -> Phase 3 -> Phase 4`),
     marking prior evaluation cycles `is_superseded = True` with `supersedes_eval_id` graph
     pointers while keeping the active evaluation phase's `MAIN_REPORT` and post-report
     `FOLLOW_UP` / `ADDENDUM` publications active (`is_superseded = False`).
  3. Registers canonical `oecd-ilibrary.org` report URLs into `AuthorityLedgerStore` (`OECD-WGB`).
  4. Persists per-Party structured Markdown snapshots (and optional full offline PDF/Markdown
     evaluation reports) into `LiveEvidenceStore` (`T1 · GLOBAL_MULTILATERAL`).
"""

from __future__ import annotations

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
    resolve_country_label_to_iso,
    resolve_jurisdiction_codes,
)
from fincrime_research.ledger.store import AuthorityLedgerStore
from fincrime_research.models import AuthorityTier, CatalogUrlEntry

if TYPE_CHECKING:
    from fincrime_research.ingestion.live_store import LiveEvidenceStore

CROSSREF_OECD_PREFIX_API_URL = "https://api.crossref.org/prefixes/10.1787/works"

# All 46 Parties to the OECD Convention on Combating Bribery of Foreign Public Officials
# in International Business Transactions.
OECD_WGB_CONVENTION_PARTIES: frozenset[str] = frozenset(
    {
        "AR",
        "AT",
        "AU",
        "BE",
        "BG",
        "BR",
        "CA",
        "CH",
        "CL",
        "CO",
        "CR",
        "CZ",
        "DE",
        "DK",
        "EE",
        "ES",
        "FI",
        "FR",
        "GB",
        "GR",
        "HR",
        "HU",
        "IE",
        "IL",
        "IS",
        "IT",
        "JP",
        "KR",
        "LT",
        "LU",
        "LV",
        "MX",
        "NL",
        "NO",
        "NZ",
        "PE",
        "PL",
        "PT",
        "RO",
        "RU",
        "SE",
        "SI",
        "SK",
        "TR",
        "US",
        "ZA",
    }
)

_CROSSREF_ERIES_QUERIES: tuple[str, ...] = (
    '"Implementing the OECD Anti-Bribery Convention" Phase',
    '"OECD Anti-Bribery Convention" Phase Report',
    '"Working Group on Bribery" Phase Report',
    '"Combating Bribery of Foreign Public Officials" "Phase 2 Report"',
    '"Review of Implementation of the Convention and 1997 Recommendation" "Phase 1 Report"',
    '"Combating Bribery of Foreign Public Officials" "Phase 1 Report"',
)

_PHASE_RE = re.compile(r"\bPhase\s*([1-4])(?:\s*(bis))?\b", re.IGNORECASE)
_COUNTRY_TAIL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"Report(?:\s+Addendum)?(?:\s+on|:)\s+(?:the\s+)?([A-Za-zÀ-ÿ\s'’-]+?)"
        r"(?:\s+[–—-]\s+Report|\s+Phase\s+[1-4]|\s+L:|\s*\(|$)",
        re.IGNORECASE,
    ),
    re.compile(
        r"Anti-Bribery\s+Convention\s+in\s+(?:the\s+)?([A-Za-zÀ-ÿ\s'’-]+?)(?:\s*\(|$)",
        re.IGNORECASE,
    ),
)

_EXCLUDED_GUIDE_KEYWORDS: tuple[str, ...] = (
    "monitoring guide",
    "information resources",
    "annual report",
)


@dataclass(frozen=True)
class OecdWgbEvaluationRecord:
    """Single OECD Working Group on Bribery country monitoring report metadata record."""

    eval_id: str
    jurisdiction_iso2: str
    country_name: str
    phase_label: str
    phase_number: int
    is_bis: bool
    report_kind: str  # MAIN_REPORT | FOLLOW_UP | ADDENDUM
    pub_date: str
    pub_year: int
    doi: str
    doi_url: str
    canonical_url: str
    title: str
    is_superseded: bool = False
    supersedes_eval_id: str | None = None

    @property
    def phase_rank(self) -> tuple[int, int]:
        return (self.phase_number, 1 if self.is_bis else 0)


def _extract_pub_date(item: dict) -> tuple[str, int]:
    for field in ("published", "published-print", "published-online", "issued"):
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


def _classify_report_kind(title: str) -> str:
    low = title.lower()
    if "addendum" in low:
        return "ADDENDUM"
    if "follow-up" in low or "follow up" in low:
        return "FOLLOW_UP"
    return "MAIN_REPORT"


def reconcile_oecd_wgb_supersession(
    records: Sequence[OecdWgbEvaluationRecord],
) -> list[OecdWgbEvaluationRecord]:
    """
    Compute deterministic Phase `1 -> 1bis -> 2 -> 3 -> 3bis -> 4` supersession chains per Party.

    Rules:
      - Within each jurisdiction, find the highest `phase_rank` observed.
      - Any evaluation belonging to an earlier `phase_rank` is marked `is_superseded = True`
        with `supersedes_eval_id` pointing to the next chronologically higher phase's primary
        report (`MAIN_REPORT` preferred, else earliest report in that higher phase).
      - Within the active highest `phase_rank`, the `MAIN_REPORT` and any post-report
        `FOLLOW_UP` / `ADDENDUM` evaluations remain active (`is_superseded = False`),
        with `MAIN_REPORT` pointing `supersedes_eval_id` back to the immediately preceding
        phase's `MAIN_REPORT` so full Phase 1->4 audit provenance is traversable.
    """
    from fincrime_research.ingestion.extractor import CrawlbergKreuzbergExtractor
    from fincrime_research.ingestion.us_nexus import slice_us_nexus_snapshot

    by_iso: dict[str, list[OecdWgbEvaluationRecord]] = defaultdict(list)
    for rec in records:
        by_iso[rec.jurisdiction_iso2].append(rec)

    reconciled: list[OecdWgbEvaluationRecord] = []
    kind_priority = {"MAIN_REPORT": 0, "FOLLOW_UP": 1, "ADDENDUM": 2}

    for iso2 in sorted(by_iso):
        country_recs = sorted(
            by_iso[iso2],
            key=lambda r: (r.phase_rank, kind_priority.get(r.report_kind, 9), r.pub_date, r.doi),
        )
        phases_sorted = sorted({r.phase_rank for r in country_recs})
        highest_phase = phases_sorted[-1]

        anchor_by_phase: dict[tuple[int, int], OecdWgbEvaluationRecord] = {}
        for pr in phases_sorted:
            in_phase = [r for r in country_recs if r.phase_rank == pr]
            mains = [r for r in in_phase if r.report_kind == "MAIN_REPORT"]
            anchor_by_phase[pr] = mains[-1] if mains else in_phase[0]

        prev_anchor_by_phase: dict[tuple[int, int], str | None] = {}
        for idx, pr in enumerate(phases_sorted):
            prev_anchor_by_phase[pr] = (
                anchor_by_phase[phases_sorted[idx - 1]].eval_id if idx > 0 else None
            )

        for rec in country_recs:
            is_old_phase = rec.phase_rank < highest_phase
            # Also handle duplicate earlier MAIN_REPORT inside the same phase if re-issued
            active_anchor = anchor_by_phase[rec.phase_rank]
            is_dup_old_main = (
                rec.report_kind == "MAIN_REPORT" and rec.eval_id != active_anchor.eval_id
            )
            superseded = is_old_phase or is_dup_old_main

            if rec.eval_id == active_anchor.eval_id:
                supersedes_id = prev_anchor_by_phase[rec.phase_rank]
            elif rec.report_kind in ("FOLLOW_UP", "ADDENDUM") and active_anchor.eval_id != rec.eval_id:
                supersedes_id = None
            else:
                supersedes_id = None

            reconciled.append(
                OecdWgbEvaluationRecord(
                    eval_id=rec.eval_id,
                    jurisdiction_iso2=rec.jurisdiction_iso2,
                    country_name=rec.country_name,
                    phase_label=rec.phase_label,
                    phase_number=rec.phase_number,
                    is_bis=rec.is_bis,
                    report_kind=rec.report_kind,
                    pub_date=rec.pub_date,
                    pub_year=rec.pub_year,
                    doi=rec.doi,
                    doi_url=rec.doi_url,
                    canonical_url=rec.canonical_url,
                    title=rec.title,
                    is_superseded=superseded,
                    supersedes_eval_id=supersedes_id,
                )
            )

    return reconciled


def parse_oecd_wgb_crossref_items(items: Iterable[dict]) -> list[OecdWgbEvaluationRecord]:
    """
    Deterministically filter and normalize Crossref `10.1787` JSON items into reconciled
    `OecdWgbEvaluationRecord` objects across OECD Anti-Bribery Convention Parties.
    """
    raw_by_doi: dict[str, OecdWgbEvaluationRecord] = {}

    for it in items:
        if not isinstance(it, dict):
            continue
        doi = str(it.get("DOI") or "").strip()
        if not doi.lower().startswith("10.1787/") or not doi.lower().endswith("-en"):
            continue

        title_main = " ".join(str(x) for x in (it.get("title") or []) if x).strip()
        subtitle = " ".join(str(x) for x in (it.get("subtitle") or []) if x).strip()
        combined = f"{title_main}: {subtitle}" if subtitle else title_main
        low = combined.lower()

        if any(bad in low for bad in _EXCLUDED_GUIDE_KEYWORDS):
            continue
        if not (
            "anti-bribery" in low
            or "bribery convention" in low
            or "foreign bribery" in low
            or "combating bribery of foreign public officials" in low
            or "1997 recommendation" in low
        ):
            continue

        pm = _PHASE_RE.search(combined)
        phase_num: int | None = int(pm.group(1)) if pm else None
        is_bis = bool(pm and pm.group(2))
        if phase_num is None and "implementing the oecd anti-bribery convention in " in low:
            # Special OECD title format e.g. 'Implementing the OECD Anti-Bribery Convention in Luxembourg' (2024 Phase 4)
            phase_num = 4
            is_bis = False
        if phase_num is None:
            continue

        country_raw = ""
        for pat in _COUNTRY_TAIL_PATTERNS:
            cm = pat.search(title_main) or pat.search(combined)
            if cm:
                country_raw = re.sub(r"\s+", " ", cm.group(1)).strip(" :;-–—")
                break
        if not country_raw:
            continue

        iso2 = resolve_country_label_to_iso(country_raw)
        if not iso2 or iso2 not in OECD_WGB_CONVENTION_PARTIES:
            continue

        phase_label = f"Phase {phase_num}{'bis' if is_bis else ''}"
        kind = _classify_report_kind(combined)
        pub_date, pub_year = _extract_pub_date(it)
        doi_slug = doi.split("/", 1)[1]
        canonical_url = f"https://www.oecd-ilibrary.org/content/publication/{doi_slug}"
        doi_url = f"https://doi.org/{doi}"
        eval_id = f"OECD-WGB:{iso2}:P{phase_num}{'BIS' if is_bis else ''}:{kind}:{pub_year}:{doi_slug}"

        raw_by_doi[doi.lower()] = OecdWgbEvaluationRecord(
            eval_id=eval_id,
            jurisdiction_iso2=iso2,
            country_name=country_raw,
            phase_label=phase_label,
            phase_number=phase_num,
            is_bis=is_bis,
            report_kind=kind,
            pub_date=pub_date,
            pub_year=pub_year,
            doi=doi,
            doi_url=doi_url,
            canonical_url=canonical_url,
            title=re.sub(r"\s+", " ", title_main).strip(),
        )

    return reconcile_oecd_wgb_supersession(list(raw_by_doi.values()))


def fetch_oecd_wgb_crossref_catalog(
    *,
    rows_per_query: int = 250,
    fetcher: SinglePassFetcher | None = None,
) -> list[OecdWgbEvaluationRecord]:
    """
    Single-pass harvest OECD Working Group on Bribery Phase 1–4 Country Monitoring Reports
    from Crossref's CC0-1.0 REST API (`prefix 10.1787`).
    """
    active_fetcher: SinglePassFetcher = fetcher or (
        lambda u: urllib_single_pass_fetch(u, timeout_sec=35, max_bytes=10_000_000)
    )
    merged_items: dict[str, dict] = {}

    for query in _CROSSREF_ERIES_QUERIES:
        q_enc = urllib.parse.quote(query)
        url = (
            f"{CROSSREF_OECD_PREFIX_API_URL}?query.bibliographic={q_enc}"
            f"&rows={rows_per_query}"
            f"&select=DOI,title,subtitle,published,published-print,published-online,URL"
        )
        res = active_fetcher(url)
        if res.status != 200 or not res.body:
            raise RuntimeError(
                f"Crossref OECD 10.1787 query failed ({query}): {res.error or res.status}"
            )
        payload = json.loads(res.body.decode("utf-8"))
        for item in (payload.get("message") or {}).get("items") or []:
            doi = str(item.get("DOI") or "").strip().lower()
            if doi:
                merged_items[doi] = item

    return parse_oecd_wgb_crossref_items(merged_items.values())


def save_oecd_wgb_snapshot_json(
    records: Sequence[OecdWgbEvaluationRecord],
    output_path: Path | str,
) -> None:
    """Serialize CC0-1.0 Crossref-derived OECD WGB Phase 1–4 catalog JSON."""
    path = Path(output_path)
    parties = sorted({r.jurisdiction_iso2 for r in records})
    payload = {
        "source_id": "OECD-WGB",
        "license": "CC0-1.0 (Crossref Bibliographic Metadata — DOI prefix 10.1787)",
        "api_source": CROSSREF_OECD_PREFIX_API_URL,
        "generated_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "party_count": len(parties),
        "evaluation_count": len(records),
        "parties": parties,
        "evaluations": [asdict(r) for r in records],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_oecd_wgb_snapshot_json(snapshot_path: Path | str) -> list[OecdWgbEvaluationRecord]:
    """Load `OecdWgbEvaluationRecord` entries from `data/seeders/oecd_wgb_evaluations.json`."""
    payload = json.loads(Path(snapshot_path).read_text(encoding="utf-8"))
    raw_list = payload.get("evaluations") or []
    return [OecdWgbEvaluationRecord(**item) for item in raw_list]


def register_oecd_wgb_catalog_in_store(
    ledger: AuthorityLedgerStore,
    records: Sequence[OecdWgbEvaluationRecord],
) -> int:
    """Register OECD WGB Phase 1–4 `oecd-ilibrary.org` URLs into `ledger_url_catalog`."""
    entries = [
        CatalogUrlEntry(
            url=rec.canonical_url,
            source_id="OECD-WGB",
            primary_iso=rec.jurisdiction_iso2,
            jurisdictions=(rec.jurisdiction_iso2,),
            detected_year=rec.pub_year,
            lastmod=rec.pub_date,
            content_type="REPORT_LANDING",
        )
        for rec in records
    ]
    return ledger.upsert_catalog_urls(entries)


def seed_oecd_wgb_snapshot(
    ledger: AuthorityLedgerStore,
    snapshot_path: Path | str,
) -> int:
    """Seed `AuthorityLedgerStore` directly from `data/seeders/oecd_wgb_evaluations.json`."""
    records = load_oecd_wgb_snapshot_json(snapshot_path)
    return register_oecd_wgb_catalog_in_store(ledger, records)


def ingest_oecd_wgb_catalog_snapshots(
    live_store: LiveEvidenceStore,
    records: Sequence[OecdWgbEvaluationRecord],
) -> tuple[int, int]:
    """
    Persist per-Party structured Markdown snapshots (`OECD-WGB`, `T1 · GLOBAL_MULTILATERAL`)
    into `LiveEvidenceStore` summarizing active OECD Anti-Bribery Convention monitoring phase,
    follow-up reports, and superseded prior phases. Returns `(parties_ingested, slices_saved)`.
    """
    from fincrime_research.ingestion.extractor import CrawlbergKreuzbergExtractor
    from fincrime_research.ingestion.us_nexus import slice_us_nexus_snapshot

    by_iso: dict[str, list[OecdWgbEvaluationRecord]] = defaultdict(list)
    for rec in records:
        by_iso[rec.jurisdiction_iso2].append(rec)

    extractor = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)
    parties_count = 0
    slices_count = 0

    for iso2, c_recs in sorted(by_iso.items()):
        active = [r for r in c_recs if not r.is_superseded]
        superseded = [r for r in c_recs if r.is_superseded]
        if not active:
            continue

        highest_rec = max(active, key=lambda r: (r.phase_rank, r.pub_date))
        active_phase = active[0].phase_label
        country_display = highest_rec.country_name
        latest_pub = max(r.pub_date for r in active)

        mains = [r for r in active if r.report_kind == "MAIN_REPORT"]
        followups = [r for r in active if r.report_kind in ("FOLLOW_UP", "ADDENDUM")]
        main_rec = mains[-1] if mains else active[0]

        sup_phases = sorted({r.phase_label for r in superseded})
        sup_note = (
            f"superseding earlier {', '.join(sup_phases)} monitoring cycles"
            if sup_phases
            else "initial published Convention monitoring cycle"
        )
        fu_note = (
            f" with {len(followups)} active follow-up/addendum evaluation(s) through {latest_pub}"
            if followups
            else ""
        )

        lines = [
            f"# OECD Working Group on Bribery Country Monitoring Profile — {country_display} ({iso2})",
            "",
            f"## Active Anti-Bribery Convention Foreign Bribery Monitoring Phase ({active_phase})",
            "",
            (
                f"{country_display} ({iso2}) is a Party to the OECD Anti-Bribery Convention evaluated "
                f"by the OECD Working Group on Bribery at {active_phase} ({sup_note}), anchored by "
                f"'{main_rec.title}' (published {main_rec.pub_date}, DOI {main_rec.doi}){fu_note}."
            ),
            "",
            "| Evaluation Cycle | Report Kind | Publication Date | Status | Official DOI | Title |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for r in sorted(c_recs, key=lambda x: (x.phase_rank, x.pub_date), reverse=True):
            status_lbl = "ACTIVE" if not r.is_superseded else "SUPERSEDED"
            lines.append(
                f"| {r.phase_label} | {r.report_kind} | {r.pub_date} | {status_lbl} | {r.doi} | {r.title} |"
            )

        snap = extractor.snapshot_from_markdown(
            markdown_body="\n".join(lines),
            source_url=f"{highest_rec.canonical_url}#catalog-profile",
            source_id="OECD-WGB",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso=iso2,
            pub_date=latest_pub,
        )
        cands = slice_us_nexus_snapshot(snap)
        saved = live_store.save_snapshot_and_slices(
            snap,
            cands,
            auto_tag_text_jurisdictions=False,
        )
        parties_count += 1
        slices_count += len(saved)

    return parties_count, slices_count


def ingest_oecd_wgb_report_file(
    live_store: LiveEvidenceStore,
    file_path: Path | str,
    *,
    jurisdiction_code_or_name: str,
    phase_label: str,
    pub_date: str,
    canonical_url: str = "https://www.oecd-ilibrary.org/governance/implementing-the-oecd-anti-bribery-convention_19900120",
) -> int:
    """
    Ingest a full user-downloaded OECD Working Group on Bribery Phase 1–4 evaluation PDF or
    Markdown report into `LiveEvidenceStore` via `CrawlbergKreuzbergExtractor` + FSM slicing.
    """
    from fincrime_research.ingestion.extractor import CrawlbergKreuzbergExtractor
    from fincrime_research.ingestion.us_nexus import slice_us_nexus_snapshot

    iso2, _, _ = resolve_jurisdiction_codes(jurisdiction_code_or_name)
    path = Path(file_path)
    extractor = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)

    if path.suffix.lower() in {".md", ".markdown", ".txt"}:
        md_body = path.read_text(encoding="utf-8")
    else:
        raw = path.read_bytes()
        mime = "application/pdf" if path.suffix.lower() == ".pdf" else "text/html"
        md_body = extractor.bytes_to_markdown(raw, mime_type=mime)

    prefixed = f"# OECD Working Group on Bribery {phase_label} Evaluation — {iso2} ({pub_date})\n\n{md_body}"
    snap = extractor.snapshot_from_markdown(
        markdown_body=prefixed,
        source_url=canonical_url,
        source_id="OECD-WGB",
        authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        jurisdiction_iso=iso2,
        pub_date=pub_date,
    )
    cands = slice_us_nexus_snapshot(snap)
    saved = live_store.save_snapshot_and_slices(
        snap,
        cands,
        auto_tag_text_jurisdictions=False,
    )
    return len(saved)
