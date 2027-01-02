"""
Bounded, Cache-First On-Demand Country Lead Fetcher (`UD-003`, `UD-005`, `UD-012`, `UD-024`, `LD-018`, Milestone M10).

Connects the Step-0 `AuthorityLedgerStore` (`ledger_url_catalog` + `country_authorities` +
`dossier.metrics_requiring_web_delta`) directly into `SectionResearchOrchestrator` via
`CrawlbergKreuzbergExtractor` and deterministic Heading-Stack / Pipe-Table FSM slicing:

  1. Filters ledger sources by Gate A compatibility (`minimum_tier`, `slot_class`,
     `allowed_lenses`, `allowed_source_ids`).
  2. Ranks uncached country-matched `CatalogUrlEntry` leads and seeded domestic regulator
     leads (`Egmont FIUs`, `BIS Central Banks`, `fatf_rag.db`-vouched agencies) by trigger-slug
     relevance, report/PDF priority (`ocindex_profile_*_2025.pdf`, `/publications/`), tier, and
     recency (`fatf_high_water_mark_date` when `slot.fatf_metric in metrics_requiring_web_delta`).
  3. Enforces bounded per-slot and per-run HTTP budgets (`retry_count=0`, `robots.txt` respected).
  4. Negative-caches failed/blocked URLs in `web_snapshots` and logs `ManualInventoryItem`
     escalations to `manual_inventory_queue` (`UD-012`).
  5. Slices fetched documents whole-snapshot into `LiveEvidenceStore` so one fetched country
     report serves all 10 sections of that country with zero redundant network requests.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Sequence

from fincrime_research.ingestion.extractor import CrawlbergKreuzbergExtractor
from fincrime_research.ingestion.live_store import LiveEvidenceStore
from fincrime_research.ingestion.markdown_fsm import MarkdownSliceCandidate
from fincrime_research.ingestion.us_nexus import slice_us_nexus_snapshot
from fincrime_research.ledger.store import (
    DOMESTIC_AUTHORITY_ALLOWED_CLASSES,
    AuthorityLedgerStore,
    normalize_host,
)
from fincrime_research.models import (
    AuthorityTier,
    CatalogUrlEntry,
    EscalationRoute,
    IngestionMode,
    JurisdictionLens,
    LedgerSource,
    ManualInventoryItem,
    NonReadableReason,
)
from fincrime_research.specs.subject_map import SubjectSlotSpec
from fincrime_research.vault.fatf_bridge import CountryPreflightDossier

# Sources resolved exclusively via local SQLite vaults or non-HTML structured feeds
_SKIP_ONDEMAND_SOURCE_IDS: frozenset[str] = frozenset(
    {
        "FATF-MER-FUR",
        "FATF-TYP",
        "WB-WGI",
        "US-INCSR",
        "OECD-WGB",  # Cataloged via CC0 Crossref 10.1787; oecd.org/ilibrary landing pages return WAF 403
        "UN-SANCTIONS",
        "EU-SANCTIONS",
        "UK-OFSI",
        "EGMONT-ROSTER",
        "BIS-CBANKS",
        "IOSCO-DIRECTORY",
    }
)

_NON_EVIDENTIARY_URL_RE = re.compile(
    r"(?:/events?/|/team/|/login|/logout|/register|/subscribe|/payment/|/contact|/privacy-policy|/forgot-password)",
    re.IGNORECASE,
)

_DOMESTIC_DOC_HINT_RE = re.compile(
    r"(?:annual[-_]?report|national[-_]?risk|nra|aml|cft|supervis|enforcement|typolog|bulletin|circular)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CandidateLead:
    url: str
    source_id: str
    authority_tier: AuthorityTier
    pub_date: str | None
    is_domestic_authority: bool = False
    ledger_source_id: str | None = None
    score: tuple[int, int, int, str] = (0, 0, 0, "")


@dataclass
class LeadFetchSummary:
    attempted_urls: int = 0
    succeeded_snapshots: int = 0
    saved_slices: int = 0
    escalated_urls: int = 0
    cache_hits_skipped: int = 0


def _extract_pub_date_from_entry(entry: CatalogUrlEntry) -> str | None:
    if entry.lastmod and len(entry.lastmod) >= 10 and entry.lastmod[:4].isdigit():
        return entry.lastmod[:10]
    if entry.detected_year:
        return f"{entry.detected_year:04d}-01-01"
    return None


class OnDemandLeadFetcher:
    """Bounded cache-first Tier-1 country lead fetcher wired into `SectionResearchOrchestrator`."""

    def __init__(
        self,
        ledger_store: AuthorityLedgerStore,
        live_store: LiveEvidenceStore,
        extractor: CrawlbergKreuzbergExtractor | None = None,
        *,
        max_fetches_per_slot: int = 2,
        max_fetches_per_run: int = 12,
        follow_domestic_outbound_pdf: bool = True,
    ) -> None:
        self.ledger_store = ledger_store
        self.live_store = live_store
        self.extractor = extractor or CrawlbergKreuzbergExtractor(prefer_crawlberg=False)
        self.max_fetches_per_slot = max(0, max_fetches_per_slot)
        self.max_fetches_per_run = max(0, max_fetches_per_run)
        self.follow_domestic_outbound_pdf = follow_domestic_outbound_pdf
        self.summary = LeadFetchSummary()
        self._sources_by_id: dict[str, LedgerSource] = {
            s.source_id: s for s in self.ledger_store.list_sources()
        }

    def reset_run_budget(self) -> None:
        self.summary = LeadFetchSummary()

    def _eligible_sources_for_slot(self, slot: SubjectSlotSpec) -> list[LedgerSource]:
        eligible: list[LedgerSource] = []
        for src in self._sources_by_id.values():
            if src.source_id in _SKIP_ONDEMAND_SOURCE_IDS:
                continue
            if src.ingestion_mode == IngestionMode.LOCAL_SQLITE:
                continue
            if not src.tier.satisfies(slot.minimum_tier):
                continue
            if slot.slot_class not in src.allowed_slot_classes:
                continue
            if slot.allowed_lenses and src.lens not in slot.allowed_lenses:
                continue
            if slot.allowed_source_ids and src.source_id not in slot.allowed_source_ids:
                continue
            eligible.append(src)
        return eligible

    def select_candidate_leads(
        self,
        slot: SubjectSlotSpec,
        dossier: CountryPreflightDossier,
        *,
        min_pub_date: str | None = None,
    ) -> list[CandidateLead]:
        """Deterministically gather and rank Gate-A-eligible country leads for `slot`."""
        min_year: int | None = None
        if min_pub_date and len(min_pub_date) >= 4 and min_pub_date[:4].isdigit():
            min_year = int(min_pub_date[:4])

        # Apply FATF High-Water-Mark delta floor when a FATF metric is flagged out-of-sync
        if (
            slot.fatf_metric
            and slot.fatf_metric in dossier.metrics_requiring_web_delta
            and dossier.fatf_high_water_mark_date
            and dossier.fatf_high_water_mark_date[:4].isdigit()
        ):
            hwm_year = int(dossier.fatf_high_water_mark_date[:4])
            min_year = max(min_year or 0, hwm_year)

        trigger_tokens: list[str] = []
        for pat in slot.trigger_patterns:
            for tok in re.findall(r"[a-z0-9]{4,}", pat.lower()):
                if tok not in {"conclusion", "conclusions", "weighting", "criterion"} and tok not in trigger_tokens:
                    trigger_tokens.append(tok)

        eligible_sources = self._eligible_sources_for_slot(slot)
        eligible_ids = [s.source_id for s in eligible_sources]
        candidates_by_url: dict[str, CandidateLead] = {}

        if eligible_ids:
            isos_to_check = list(dict.fromkeys([dossier.canonical_iso2, dossier.parent_iso2]))
            for iso_code in isos_to_check:
                entries = self.ledger_store.query_catalog_urls(
                    jurisdiction_iso=iso_code,
                    min_year=min_year,
                    source_ids=eligible_ids,
                )
                for entry in entries:
                    if _NON_EVIDENTIARY_URL_RE.search(entry.url):
                        continue
                    # Skip SPA non-HTML routes that require client-side JS when a PDF sibling exists
                    if "ocindex.net/country/" in entry.url:
                        continue
                    src = self._sources_by_id.get(entry.source_id)
                    if src is None:
                        continue
                    url_low = entry.url.lower()
                    slug_hits = sum(1 for tok in trigger_tokens if tok in url_low)
                    is_report_or_pdf = int(
                        url_low.endswith(".pdf")
                        or "/publications/" in url_low
                        or "/report" in url_low
                        or "ocindex_profile_" in url_low
                    )
                    tier_priority = 4 - int(src.tier)  # T1=3, T2=2, T3=1
                    pub_dt = _extract_pub_date_from_entry(entry)
                    recency_key = pub_dt or "0000-00-00"
                    score = (slug_hits, is_report_or_pdf, tier_priority, recency_key)
                    candidates_by_url[entry.url] = CandidateLead(
                        url=entry.url,
                        source_id=entry.source_id,
                        authority_tier=src.tier,
                        pub_date=pub_dt,
                        is_domestic_authority=False,
                        score=score,
                    )

        # Include seeded domestic authorities (Egmont FIU, BIS Central Bank, fatf_rag.db supervisors)
        domestic_allowed = (
            slot.slot_class in DOMESTIC_AUTHORITY_ALLOWED_CLASSES
            and (not slot.allowed_lenses or JurisdictionLens.DOMESTIC_PRIMARY in slot.allowed_lenses)
            and not slot.allowed_source_ids
        )
        if domestic_allowed:
            domestic_auths = self.ledger_store.query_country_authorities(dossier.canonical_iso2)
            for auth in domestic_auths:
                if not auth.tier.satisfies(slot.minimum_tier):
                    continue
                if not auth.homepage_url.startswith(("http://", "https://")):
                    continue
                if auth.homepage_url not in candidates_by_url:
                    tier_priority = 4 - int(auth.tier)
                    # Rank harvested specific report URLs ahead of generic regulator homepages
                    score = (0, 0, tier_priority, "0000-00-00")
                    candidates_by_url[auth.homepage_url] = CandidateLead(
                        url=auth.homepage_url,
                        source_id=auth.authority_id,
                        authority_tier=auth.tier,
                        pub_date=None,
                        is_domestic_authority=True,
                        ledger_source_id=auth.vouched_by_source_id or "EGMONT-ROSTER",
                        score=score,
                    )

        ranked = sorted(
            candidates_by_url.values(),
            key=lambda c: c.score,
            reverse=True,
        )
        return ranked

    def _record_escalation_and_negative_cache(
        self,
        lead: CandidateLead,
        snap,
    ) -> None:
        # Only negative-cache in `web_snapshots` when we received an actual origin response
        # or robots.txt block; transient offline/DNS errors (`http_status is None`) must not
        # poison persistent `live_evidence.db` against future online runs.
        if snap.robots_disallowed or snap.http_status is not None:
            self.live_store.save_snapshot_and_slices(
                snap,
                (),
                auto_tag_text_jurisdictions=False,
            )
        host = normalize_host(lead.url)
        if snap.robots_disallowed:
            reason = NonReadableReason.ROBOTS_DISALLOWED
            route = EscalationRoute.HUMAN_INVENTORY
        elif snap.http_status in (401, 403, 429):
            reason = NonReadableReason.HTTP_403_OR_WAF
            route = EscalationRoute.CHROMIUM_OR_HUMAN
        elif snap.http_status == 200 and len(snap.markdown_body.strip()) < 80:
            reason = NonReadableReason.SPA_NON_XML_RESPONSE
            route = EscalationRoute.CHROMIUM_HEADLESS
        else:
            reason = NonReadableReason.TRANSPORT_OR_TLS_ERROR
            route = EscalationRoute.CHROMIUM_OR_HUMAN

        fk_source_id = lead.ledger_source_id or lead.source_id
        if fk_source_id not in self._sources_by_id:
            fk_source_id = "EGMONT-ROSTER"

        self.ledger_store.log_manual_inventory_item(
            ManualInventoryItem(
                source_id=fk_source_id,
                domain=host,
                target_url=lead.url,
                reason_code=reason,
                escalation_route=route,
                http_status=snap.http_status,
                detail=snap.fetch_error or "Empty/SPA shell (<80 chars Markdown)",
                logged_at=datetime.now(timezone.utc).isoformat(),
            )
        )
        self.summary.escalated_urls += 1

    def _fetch_one_lead(
        self,
        lead: CandidateLead,
        slot: SubjectSlotSpec,
        jurisdiction_iso: str,
    ) -> tuple[int, Sequence[str]]:
        """Fetch and FSM-slice a single lead URL. Returns `(slices_saved, outbound_pdf_urls)`."""
        self.summary.attempted_urls += 1
        pub_date = lead.pub_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        snap = self.extractor.fetch_and_snapshot(
            lead.url,
            source_id=lead.source_id,
            authority_tier=lead.authority_tier,
            jurisdiction_iso=jurisdiction_iso,
            pub_date=pub_date,
        )
        if snap.robots_disallowed or snap.fetch_error or len(snap.markdown_body.strip()) < 80:
            self._record_escalation_and_negative_cache(lead, snap)
            return (0, ())

        raw_candidates = slice_us_nexus_snapshot(snap)
        trig_res = [re.compile(re.escape(t), re.IGNORECASE) for t in slot.trigger_patterns]
        tagged_candidates: list[MarkdownSliceCandidate] = []
        for cand in raw_candidates:
            hay = f"{cand.micro_header}\n{cand.raw_body}"
            hint = slot.slot_id if (trig_res and any(rx.search(hay) for rx in trig_res)) else None
            tagged_candidates.append(
                MarkdownSliceCandidate(
                    slice_kind=cand.slice_kind,
                    micro_header=cand.micro_header,
                    raw_body=cand.raw_body,
                    md_line_start=cand.md_line_start,
                    md_line_end=cand.md_line_end,
                    slot_hint=hint,
                )
            )

        saved = self.live_store.save_snapshot_and_slices(
            snap,
            tagged_candidates,
            auto_tag_text_jurisdictions=True,
        )
        self.summary.succeeded_snapshots += 1
        self.summary.saved_slices += len(saved)
        return (len(saved), snap.outbound_pdf_urls)

    def ensure_leads_fetched_for_slot(
        self,
        slot: SubjectSlotSpec,
        dossier: CountryPreflightDossier,
        *,
        min_pub_date: str | None = None,
    ) -> int:
        """
        Fetch up to `max_fetches_per_slot` uncached country leads (bounded by `max_fetches_per_run`)
        into `live_store` and return the count of newly persisted slices.
        """
        if self.max_fetches_per_slot <= 0 or self.summary.attempted_urls >= self.max_fetches_per_run:
            return 0

        candidates = self.select_candidate_leads(slot, dossier, min_pub_date=min_pub_date)
        slot_attempts = 0
        new_slices = 0

        for lead in candidates:
            if slot_attempts >= self.max_fetches_per_slot:
                break
            if self.summary.attempted_urls >= self.max_fetches_per_run:
                break
            if self.live_store.has_snapshot_for_url(lead.url):
                self.summary.cache_hits_skipped += 1
                continue

            slot_attempts += 1
            saved_cnt, outbound_pdfs = self._fetch_one_lead(
                lead,
                slot,
                jurisdiction_iso=dossier.canonical_iso2,
            )
            new_slices += saved_cnt

            # If a seeded domestic regulator homepage links directly to an NRA / Annual Report PDF,
            # opportunistically fetch 1 matching same-domain PDF within remaining budgets.
            if (
                lead.is_domestic_authority
                and self.follow_domestic_outbound_pdf
                and outbound_pdfs
                and slot_attempts < self.max_fetches_per_slot
                and self.summary.attempted_urls < self.max_fetches_per_run
            ):
                base_host = normalize_host(lead.url)
                trig_res = [re.compile(re.escape(t), re.IGNORECASE) for t in slot.trigger_patterns]
                for pdf_url in outbound_pdfs:
                    if normalize_host(pdf_url) != base_host:
                        continue
                    if self.live_store.has_snapshot_for_url(pdf_url):
                        continue
                    path_part = urllib.parse.urlsplit(pdf_url).path or ""
                    if _DOMESTIC_DOC_HINT_RE.search(path_part) or any(
                        rx.search(path_part) for rx in trig_res
                    ):
                        pdf_lead = CandidateLead(
                            url=pdf_url,
                            source_id=lead.source_id,
                            authority_tier=lead.authority_tier,
                            pub_date=lead.pub_date,
                            is_domestic_authority=True,
                            ledger_source_id=lead.ledger_source_id,
                        )
                        slot_attempts += 1
                        p_saved, _ = self._fetch_one_lead(
                            pdf_lead,
                            slot,
                            jurisdiction_iso=dossier.canonical_iso2,
                        )
                        new_slices += p_saved
                        break

        return new_slices
