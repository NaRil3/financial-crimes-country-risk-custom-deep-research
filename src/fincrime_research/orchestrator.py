"""
End-to-End Validation-First Section Research Orchestrator (`UD-001`..`UD-006`, `UD-013`, Milestone M5).

Executes the deterministic state machine for `<country_iso> <report_section> <min_pub_date>`:
  1. Compiles Step-0 `CountryPreflightDossier` (`AuthorityLedgerStore` + `FatfVaultClient` + `IndicesVaultStore`).
  2. Resolves `deterministic_fatf_truth` and `deterministic_index_vault` slots directly (`ZERO_LLM`).
  3. Gathers Tier-0 stitched `EV-FATF-*` chunks, `EV-INCSR-*` chapters, and Tier-1 `EV-WEB-*` FSM slices
     for `validated_claim` slots.
  4. Runs a bounded `K = 3` typed-rejection retry loop pairing an injectable `ClaimExtractor`
     (`DeterministicVerbatimClaimExtractor` offline default or `LocalOpenAIGrammarExtractor` for
     14B–32B local models) with `FourGateValidator`.
  5. Compiles interlocked Markdown tables (`Table A`, `Table B`, `Table C`).
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from dataclasses import dataclass
from typing import Protocol, Sequence

from fincrime_research.ingestion.lead_fetcher import OnDemandLeadFetcher
from fincrime_research.ingestion.live_store import LiveEvidenceStore
from fincrime_research.ledger.iso_matcher import extract_iso_codes_from_text
from fincrime_research.ledger.store import AuthorityLedgerStore
from fincrime_research.models import AuthorityTier, JurisdictionLens, LlmExecutionMode
from fincrime_research.security import safe_urlopen, validate_http_url
from fincrime_research.specs.subject_map import (
    MustNotCoverFence,
    ResolutionMechanism,
    SubjectMapSpec,
    SubjectSlotSpec,
)
from fincrime_research.validation.compiler import (
    ResolvedCountryDossierDeliverable,
    ResolvedSectionDeliverable,
    SectionDeliverableCompiler,
    compile_country_dossier,
)
from fincrime_research.validation.gates import (
    EXPLICIT_ABSENCE_RE,
    CandidateClaim,
    FourGateValidator,
    LocalOpenAIGrammarJudge,
    RuleBasedEntailmentGuard,
)
from fincrime_research.vault import (
    CountryPreflightDossier,
    FatfVaultClient,
    IncsrVintageStore,
    IndicesVaultStore,
    PreflightTruthResolver,
)

_SENTENCE_SPLIT_RE = re.compile(
    r"(?<!\bNo\.)(?<!\bVol\.)(?<!\bArt\.)(?<!\bSec\.)(?<!\bFig\.)(?<!\bvs\.)(?<=[.!?])\s+|\n+"
)

# Flattened PDF rating-matrix rows (e.g. "Financial intelligence Low Moderate Moderate Moderate Low Low")
_FLATTENED_RATING_ROW_RE = re.compile(
    r"\b(?:Low|Moderate|Substantial|High|ME|LE|SE|HE|LC|PC|NC)\b"
    r"(?:\s+\b(?:Low|Moderate|Substantial|High|ME|LE|SE|HE|LC|PC|NC)\b){2,}"
)
_META_CONCLUSION_TRIGGER_RE = re.compile(
    r"^(?:Conclusions?\s+on\b|Weighting\s+and\s+Conclusion\b|Criterion\s+\d+\b)",
    re.IGNORECASE,
)


def _compile_trigger_regex(pattern: str) -> re.Pattern[str]:
    """
    Compile a slot `trigger_patterns` entry safely: enforce word boundaries (`\\b...\\b`) on
    short tokens (`<= 5` chars) and all-uppercase acronyms (`STR`, `SAR`, `PEP`, `TF`, `PF`, `NPWMD`)
    so `'STR'` never matches `'infrastructure'` while stem prefixes like `'supervis'` still match.
    """
    p = pattern.strip()
    esc = re.escape(p)
    if (len(p) <= 5 or p.isupper()) and re.fullmatch(r"[A-Za-z0-9_-]+", p):
        return re.compile(rf"\b{esc}\b", re.IGNORECASE)
    return re.compile(esc, re.IGNORECASE)


def _slice_substantive_rank(source_url: str | None) -> int:
    """
    Rank substantive full-report slices (`2`) ahead of CC0 Crossref executive-summary slices (`1`),
    and both ahead of bibliographic `#catalog-profile` posture fallbacks (`0`).
    """
    u = (source_url or "").lower()
    if u.endswith("#catalog-profile"):
        return 0
    if u.endswith("#crossref-abstract"):
        return 1
    return 2


def _is_flattened_rating_table_noise(seg: str) -> bool:
    """Detect non-pipe flattened PDF rating-box or unformatted numeric-grid lines lacking prose structure."""
    s = seg.strip()
    if not s or s.startswith("|"):
        return False
    if _FLATTENED_RATING_ROW_RE.search(s):
        return True
    tokens = s.split()
    if len(tokens) >= 12:
        num_tokens = sum(1 for tok in tokens if re.fullmatch(r"[\d,./%-]+", tok))
        if num_tokens >= 8 and (num_tokens / len(tokens)) >= 0.28:
            return True
    return False


def _build_fatf_fts5_query(trigger_patterns: Sequence[str]) -> str | None:
    """
    Compile non-structural slot `trigger_patterns` into a sanitized SQLite FTS5 boolean `OR`
    phrase query (`bm25(chunks_fts)`), excluding structural conclusion markers already handled
    by `conclusion_chunk_id`.
    """
    terms: list[str] = []
    seen: set[str] = set()
    for raw in trigger_patterns:
        t = raw.strip()
        if not t or _META_CONCLUSION_TRIGGER_RE.search(t):
            continue
        # Keep alphanumeric & space tokens only so FTS5 operators/punctuation never raise OperationalError
        cleaned = re.sub(r"[^A-Za-z0-9]+", " ", t).strip()
        if len(cleaned) < 2:
            continue
        low = cleaned.lower()
        if low not in seen:
            seen.add(low)
            terms.append(f'"{cleaned}"')
    if not terms:
        return None
    return " OR ".join(terms)


@dataclass(frozen=True)
class EvidenceWindow:
    """Normalized candidate text window handed to a `ClaimExtractor`."""

    evidence_id: str
    source_label: str
    location_anchor: str
    doc_date: str | None
    effective_as_of: str
    raw_body: str
    source_url: str | None = None
    pre_verified_source_id: str | None = None
    pre_verified_tier: AuthorityTier | None = None
    pre_verified_lens: JurisdictionLens | None = None
    is_superseded_doc: bool = False
    post_cutoff_verified: bool = False
    target_jurisdiction_isos: tuple[str, ...] = ()
    is_multi_jurisdiction_window: bool = False


class ClaimExtractor(Protocol):
    """Protocol for extracting a `CandidateClaim` from one `<1,000`-token `EvidenceWindow`."""

    def extract(
        self,
        slot: SubjectSlotSpec,
        window: EvidenceWindow,
        must_not_cover: Sequence[MustNotCoverFence] = (),
        prior_feedback: str | None = None,
    ) -> CandidateClaim | None: ...


class DeterministicVerbatimClaimExtractor:
    """
    Zero-LLM deterministic extractor (`UD-001`, `UD-013`):
    Selects the highest-scoring verbatim sentence or pipe-table row inside `window.raw_body`
    matching `slot.trigger_patterns` while respecting `must_not_cover` fences, and emits
    `fact_claim == verbatim_span` (zero paraphrasing, zero hallucination surface).
    """

    def extract(
        self,
        slot: SubjectSlotSpec,
        window: EvidenceWindow,
        must_not_cover: Sequence[MustNotCoverFence] = (),
        prior_feedback: str | None = None,
    ) -> CandidateClaim | None:
        text = window.raw_body.strip()
        if not text:
            return None

        forbidden_res = [
            re.compile(p, re.IGNORECASE)
            for f in must_not_cover
            for p in f.forbidden_patterns
        ]
        trigger_res = [_compile_trigger_regex(t) for t in slot.trigger_patterns]

        segments = [seg.strip() for seg in _SENTENCE_SPLIT_RE.split(text) if len(seg.strip()) >= 35]
        if not segments:
            segments = [text]

        scored: list[tuple[int, int, int, str]] = []
        target_isos = set(window.target_jurisdiction_isos)
        header_isos = (
            set(extract_iso_codes_from_text(window.location_anchor))
            if window.is_multi_jurisdiction_window
            else set()
        )
        header_hits = sum(1 for tr in trigger_res if tr.search(window.location_anchor))

        for idx, seg in enumerate(segments):
            if seg.startswith("#") or re.fullmatch(r"\|[\s:-]+\|", seg):
                continue
            if _is_flattened_rating_table_noise(seg):
                continue
            if any(fr.search(seg) for fr in forbidden_res):
                continue
            if window.is_multi_jurisdiction_window and target_isos:
                seg_isos = set(extract_iso_codes_from_text(seg))
                if seg_isos:
                    if not (seg_isos & target_isos):
                        continue  # Row/sentence explicitly addresses another country
                elif not (header_isos & target_isos):
                    continue  # Neither sentence nor enclosing heading names target jurisdiction

            hits = sum(1 for tr in trigger_res if tr.search(seg))
            if slot.allowed_source_ids and trigger_res and (hits + header_hits) == 0:
                continue
            is_prose_or_pipe = (
                1
                if (seg.startswith("|") or bool(re.search(r"[.!?;:][\"')\]]*$", seg)))
                else 0
            )
            scored.append((hits, is_prose_or_pipe, -idx, seg))

        if not scored:
            return None

        scored.sort(reverse=True)
        best_span = scored[0][3]

        return CandidateClaim(
            slot_id=slot.slot_id,
            fact_claim=best_span,
            verbatim_span=best_span,
            raw_source_body=window.raw_body,
            evidence_id=window.evidence_id,
            source_label=window.source_label,
            location_anchor=window.location_anchor,
            doc_date=window.doc_date,
            effective_as_of=window.effective_as_of,
            source_url=window.source_url,
            pre_verified_source_id=window.pre_verified_source_id,
            pre_verified_tier=window.pre_verified_tier,
            pre_verified_lens=window.pre_verified_lens,
            is_superseded_doc=window.is_superseded_doc,
            post_cutoff_verified=window.post_cutoff_verified,
            claim_polarity=(
                "PROVEN_ABSENCE" if EXPLICIT_ABSENCE_RE.search(best_span) else "AFFIRMATIVE"
            ),
        )


class LocalOpenAIGrammarExtractor:
    """
    Grammar-constrained OpenAI-compatible JSON extractor for local 14B–32B models
    (`llama.cpp`, `vLLM`, `Ollama`), passing typed validator rejection feedback on retries.
    """

    _JSON_SCHEMA = {
        "name": "slot_claim_extraction",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "has_answer": {"type": "boolean"},
                "fact_claim": {"type": "string"},
                "verbatim_span": {"type": "string"},
                "claim_polarity": {"type": "string", "enum": ["AFFIRMATIVE", "PROVEN_ABSENCE"]},
            },
            "required": ["has_answer", "fact_claim", "verbatim_span", "claim_polarity"],
            "additionalProperties": False,
        },
    }

    def __init__(self, base_url: str, model: str, timeout_sec: int = 30) -> None:
        self.base_url = validate_http_url(
            base_url.rstrip("/"),
            allow_private_hosts=True,
            resolve_dns=False,
        )
        self.model = model
        self.timeout_sec = timeout_sec
        self.call_count = 0
        self.total_latency_ms = 0.0

    def extract(
        self,
        slot: SubjectSlotSpec,
        window: EvidenceWindow,
        must_not_cover: Sequence[MustNotCoverFence] = (),
        prior_feedback: str | None = None,
    ) -> CandidateClaim | None:
        fences_txt = ", ".join(f.belongs_to for f in must_not_cover) or "none"
        retry_note = f"\nPrevious Rejected Attempt Feedback: {prior_feedback}\n" if prior_feedback else ""
        prompt = (
            f"Required Subject ({slot.slot_id}): {slot.description}\n"
            f"Excluded Topics (must_not_cover): {fences_txt}\n"
            f"{retry_note}"
            f"Source Text ({window.evidence_id}):\n{window.raw_body}\n\n"
            "Extract one atomic falsifiable fact_claim and an EXACT character-for-character "
            "verbatim_span substring copied directly from Source Text. Every number in fact_claim "
            "must appear in verbatim_span. If Source Text does not resolve the subject, set has_answer=false."
        )
        payload = json.dumps(
            {
                "model": self.model,
                "temperature": 0.0,
                "max_tokens": 260,
                "response_format": {"type": "json_schema", "json_schema": self._JSON_SCHEMA},
                "messages": [
                    {
                        "role": "system",
                        "content": "Extract strictly grounded regulatory claims as JSON. Never paraphrase verbatim_span.",
                    },
                    {"role": "user", "content": prompt},
                ],
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        t0 = time.monotonic()
        self.call_count += 1
        with safe_urlopen(
            req,
            timeout=self.timeout_sec,
            allow_private_hosts=True,
            resolve_dns=False,
        ) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        self.total_latency_ms += (time.monotonic() - t0) * 1000.0
        parsed = json.loads(body["choices"][0]["message"]["content"])
        if not parsed.get("has_answer"):
            return None

        return CandidateClaim(
            slot_id=slot.slot_id,
            fact_claim=parsed["fact_claim"].strip(),
            verbatim_span=parsed["verbatim_span"].strip(),
            raw_source_body=window.raw_body,
            evidence_id=window.evidence_id,
            source_label=window.source_label,
            location_anchor=window.location_anchor,
            doc_date=window.doc_date,
            effective_as_of=window.effective_as_of,
            source_url=window.source_url,
            pre_verified_source_id=window.pre_verified_source_id,
            pre_verified_tier=window.pre_verified_tier,
            pre_verified_lens=window.pre_verified_lens,
            is_superseded_doc=window.is_superseded_doc,
            post_cutoff_verified=window.post_cutoff_verified,
            claim_polarity=parsed["claim_polarity"],
        )


class SectionResearchOrchestrator:
    """
    Deterministic Python state-machine orchestrator with bounded `K` validation retries (`LD-003`).
    """

    def __init__(
        self,
        preflight_resolver: PreflightTruthResolver,
        validator: FourGateValidator,
        extractor: ClaimExtractor | None = None,
        live_store: LiveEvidenceStore | None = None,
        incsr_store: IncsrVintageStore | None = None,
        lead_fetcher: OnDemandLeadFetcher | None = None,
        max_retries_per_slot: int = 3,
        max_corroborating_sources: int = 2,
    ) -> None:
        self.preflight_resolver = preflight_resolver
        self.validator = validator
        self.extractor = extractor or DeterministicVerbatimClaimExtractor()
        self.live_store = live_store
        self.incsr_store = incsr_store
        self.lead_fetcher = lead_fetcher
        self.max_retries_per_slot = max_retries_per_slot
        self.max_corroborating_sources = max(1, max_corroborating_sources)
        self.compiler = SectionDeliverableCompiler(
            validator=validator,
            fatf_vault=preflight_resolver.fatf_vault,
            indices_vault=preflight_resolver.indices_vault,
        )

    def _gather_windows_for_slot(
        self,
        slot: SubjectSlotSpec,
        dossier: CountryPreflightDossier,
        min_pub_date: str | None = None,
    ) -> list[EvidenceWindow]:
        live_windows: list[EvidenceWindow] = []
        hinted_or_delta_live_windows: list[EvidenceWindow] = []
        fatf_windows: list[EvidenceWindow] = []
        incsr_windows: list[EvidenceWindow] = []

        # 1. Tier-1 Live Evidence slices (with on-demand country lead fetch when uncached / delta-flagged)
        if self.live_store is not None:
            src_filter = tuple(sorted(slot.allowed_source_ids)) if slot.allowed_source_ids else None

            if self.lead_fetcher is not None:
                hinted = self.live_store.query_slices(
                    jurisdiction_iso=dossier.canonical_iso2,
                    slot_hint=slot.slot_id,
                    source_ids=src_filter,
                    limit=4,
                )
                needs_delta = bool(
                    slot.fatf_metric and slot.fatf_metric in dossier.metrics_requiring_web_delta
                )
                needs_non_fatf_lead = slot.fatf_metric is None or bool(slot.allowed_source_ids)
                has_matching_src_slice = False
                if slot.allowed_source_ids:
                    existing_src = [
                        s
                        for s in self.live_store.query_slices(
                            jurisdiction_iso=dossier.canonical_iso2,
                            source_ids=src_filter,
                            limit=16,
                        )
                        if _slice_substantive_rank(s.source_url) >= 2
                    ]
                    if slot.trigger_patterns and existing_src:
                        t_rx = [_compile_trigger_regex(t) for t in slot.trigger_patterns]
                        has_matching_src_slice = any(
                            any(rx.search(f"{s.micro_header}\n{s.raw_body}") for rx in t_rx)
                            for s in existing_src
                        )
                    else:
                        has_matching_src_slice = bool(existing_src)

                if not hinted and (needs_delta or (needs_non_fatf_lead and not has_matching_src_slice)):
                    self.lead_fetcher.ensure_leads_fetched_for_slot(
                        slot,
                        dossier,
                        min_pub_date=min_pub_date,
                    )

            slices = self.live_store.query_slices(
                jurisdiction_iso=dossier.canonical_iso2,
                slot_hint=slot.slot_id,
                source_ids=src_filter,
                limit=16,
            )
            if not slices:
                slices = self.live_store.query_slices(
                    jurisdiction_iso=dossier.canonical_iso2,
                    source_ids=src_filter,
                    limit=24,
                )
            if not slices and dossier.parent_iso2 != dossier.canonical_iso2:
                slices = self.live_store.query_slices(
                    jurisdiction_iso=dossier.parent_iso2,
                    source_ids=src_filter,
                    limit=24,
                )

            # Pre-filter live slices by Gate A (tier, slot_class, and allowed_lenses) so cached
            # US_CENTRIC or unrelated-class slices in live_evidence.db never starve valid
            # multilateral/FATF/domestic windows of the bounded K=3 slot retry budget.
            gate_a_slices = []
            for sl_cand in slices:
                ga = self.validator.ledger_store.validate_gate_a(
                    sl_cand.source_url,
                    minimum_tier=slot.minimum_tier,
                    slot_class=slot.slot_class,
                    jurisdiction_iso=dossier.canonical_iso2,
                )
                if not ga.passed:
                    continue
                if slot.allowed_lenses and (ga.lens is None or ga.lens not in slot.allowed_lenses):
                    continue
                gate_a_slices.append(sl_cand)
            slices = gate_a_slices

            if slot.trigger_patterns and slices:
                trig_res = [_compile_trigger_regex(t) for t in slot.trigger_patterns]

                def _hit_count(sl_item) -> int:
                    hay = f"{sl_item.micro_header}\n{sl_item.raw_body}"
                    return sum(1 for rx in trig_res if rx.search(hay))

                if slot.allowed_source_ids:
                    slices = [
                        s
                        for s in sorted(
                            slices,
                            key=lambda x: (
                                _slice_substantive_rank(x.source_url),
                                _hit_count(x),
                                x.pub_date or "",
                            ),
                            reverse=True,
                        )
                        if s.slot_hint == slot.slot_id or _hit_count(s) > 0
                    ]
                else:
                    # Require at least one trigger-pattern hit on unhinted live slices so
                    # unrelated cached snapshots (e.g. sanctions counts on an R.24 BO slot)
                    # never preempt thematic Tier-0 FATF chunks, and rank full reports ahead
                    # of #crossref-abstract and #catalog-profile fallbacks.
                    slices = [
                        s
                        for s in sorted(
                            slices,
                            key=lambda x: (_slice_substantive_rank(x.source_url), _hit_count(x)),
                            reverse=True,
                        )
                        if s.slot_hint == slot.slot_id or _hit_count(s) > 0
                    ]
            elif slices:
                slices = sorted(
                    slices,
                    key=lambda x: _slice_substantive_rank(x.source_url),
                    reverse=True,
                )

            target_isos_tuple = tuple(
                dict.fromkeys([dossier.canonical_iso2.upper(), dossier.parent_iso2.upper()])
            )
            for sl in slices[:6]:
                is_multi = sl.jurisdiction_iso is None or (
                    sl.jurisdiction_iso.upper() not in target_isos_tuple
                )
                win_obj = EvidenceWindow(
                    evidence_id=sl.evidence_id,
                    source_label=f"{sl.source_id} (`live_evidence.db`)",
                    location_anchor=f"{sl.micro_header} (L{sl.md_line_start}–{sl.md_line_end})",
                    doc_date=sl.pub_date,
                    effective_as_of=(sl.pub_date or "N/A")[:7],
                    raw_body=sl.raw_body,
                    source_url=sl.source_url,
                    pre_verified_source_id=sl.source_id,
                    post_cutoff_verified=(
                        sl.source_id in {"OECD-WGB", "IMF-FSAP-BCP", "IMF-A4"}
                    ),
                    target_jurisdiction_isos=target_isos_tuple,
                    is_multi_jurisdiction_window=is_multi,
                )
                is_explicit_hint = sl.slot_hint == slot.slot_id
                is_delta_override = bool(
                    slot.fatf_metric
                    and slot.fatf_metric in dossier.metrics_requiring_web_delta
                    and dossier.fatf_high_water_mark_date
                    and (sl.pub_date or "") > dossier.fatf_high_water_mark_date
                )
                if is_explicit_hint or is_delta_override:
                    hinted_or_delta_live_windows.append(win_obj)
                else:
                    live_windows.append(win_obj)

        # 2. Tier-0 Stitched FATF MER/FUR chunks (`fatf_rag.db`)
        fatf_allowed = (
            not slot.allowed_lenses or JurisdictionLens.GLOBAL_MULTILATERAL in slot.allowed_lenses
        ) and (not slot.allowed_source_ids or "FATF-MER-FUR" in slot.allowed_source_ids)
        fatf_vault = self.preflight_resolver.fatf_vault
        if (
            fatf_allowed
            and fatf_vault is not None
            and dossier.iso3 is not None
            and slot.fatf_metric is not None
        ):
            fts_q = _build_fatf_fts5_query(slot.trigger_patterns)
            pkt = fatf_vault.fetch_stitched_evidence_packet(
                dossier.iso3,
                slot.fatf_metric,
                sub_criterion_filter=slot.sub_criterion,
                fts_query=fts_q,
                max_primary_chunks=3,
            )
            if not pkt.chunks and fts_q is not None:
                pkt = fatf_vault.fetch_stitched_evidence_packet(
                    dossier.iso3,
                    slot.fatf_metric,
                    sub_criterion_filter=slot.sub_criterion,
                    fts_query=None,
                    max_primary_chunks=3,
                )
            in_sync = pkt.truth is not None and pkt.truth.sync_status == "IN_SYNC"
            eff_date = pkt.truth.last_updated_date if pkt.truth else None
            # When BM25 FTS5 matched thematic chunks, preserve BM25 order first (with conclusion
            # anchor immediately following); otherwise place conclusion anchor first.
            if fts_q is not None and any(not c.is_conclusion_anchor for c in pkt.chunks):
                ordered_chunks = list(pkt.chunks)
            else:
                ordered_chunks = sorted(
                    pkt.chunks,
                    key=lambda c: (0 if c.is_conclusion_anchor else 1),
                )
            for ch in ordered_chunks:
                fatf_windows.append(
                    EvidenceWindow(
                        evidence_id=ch.evidence_id,
                        source_label=f"{ch.assessing_body} {ch.report_type} (`fatf_rag.db`)",
                        location_anchor=f"{ch.micro_header} (p. {ch.page_start}–{ch.page_end})",
                        doc_date=ch.publication_date,
                        effective_as_of=eff_date or ch.publication_date,
                        raw_body=ch.raw_body,
                        source_url=None,
                        pre_verified_source_id="FATF-MER-FUR",
                        pre_verified_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                        pre_verified_lens=JurisdictionLens.GLOBAL_MULTILATERAL,
                        is_superseded_doc=False,
                        post_cutoff_verified=in_sync,
                    )
                )

        # 3. Tier-0 Multi-Vintage INCSR chapters (`incsr_vault.db`) when T2+ and US_CENTRIC allowed
        incsr_allowed = (
            int(slot.minimum_tier) >= 2
            and (not slot.allowed_lenses or JurisdictionLens.US_CENTRIC in slot.allowed_lenses)
            and (not slot.allowed_source_ids or "US-INCSR" in slot.allowed_source_ids)
        )
        if self.incsr_store is not None and incsr_allowed:
            for ch in self.incsr_store.query_active_chapters(dossier.parent_iso2):
                incsr_windows.append(
                    EvidenceWindow(
                        evidence_id=ch.evidence_id,
                        source_label=f"US-INCSR {ch.vintage_year}",
                        location_anchor=ch.micro_header,
                        doc_date=f"{ch.vintage_year}-03-01",
                        effective_as_of=str(ch.vintage_year),
                        raw_body=ch.raw_body,
                        source_url=ch.source_url,
                        pre_verified_source_id="US-INCSR",
                    )
                )

        # On FATF-metric-keyed slots without explicit source pinning, Tier-0 FATF chunks lead
        # (unless an explicit slot_hint or post-high-water-mark delta slice overrides), while
        # Tier-1 live_windows follow as corroborating / contesting secondary authorities.
        if slot.fatf_metric is not None and not slot.allowed_source_ids:
            return hinted_or_delta_live_windows + fatf_windows + live_windows + incsr_windows
        return hinted_or_delta_live_windows + live_windows + fatf_windows + incsr_windows

    def _run_section_with_dossier(
        self,
        dossier: CountryPreflightDossier,
        spec: SubjectMapSpec,
        min_pub_date: str | None = None,
    ) -> ResolvedSectionDeliverable:
        candidates_by_slot: dict[str, list[CandidateClaim]] = {}

        for slot in spec.topological_slots():
            if slot.resolution != ResolutionMechanism.VALIDATED_CLAIM:
                continue

            windows = self._gather_windows_for_slot(slot, dossier, min_pub_date=min_pub_date)
            attempted_candidates: list[CandidateClaim] = []
            passing_source_keys: set[str] = set()
            probed_secondary_sources: set[str] = set()
            feedback: str | None = None
            failed_attempts = 0

            for win in windows:
                src_key = (
                    win.pre_verified_source_id
                    or (win.source_url or "").split("/", 3)[:3][-1]
                    or win.source_label
                )
                if src_key in passing_source_keys:
                    continue

                if not passing_source_keys:
                    if failed_attempts >= self.max_retries_per_slot:
                        break
                    cand = self.extractor.extract(
                        slot=slot,
                        window=win,
                        must_not_cover=spec.must_not_cover,
                        prior_feedback=feedback,
                    )
                    if cand is None:
                        failed_attempts += 1
                        continue

                    attempted_candidates.append(cand)
                    val_res = self.validator.validate(
                        slot=slot,
                        candidate=cand,
                        jurisdiction_iso=dossier.canonical_iso2,
                        min_pub_date=min_pub_date,
                        must_not_cover=spec.must_not_cover,
                    )
                    if val_res.passed:
                        passing_source_keys.add(src_key)
                        if len(passing_source_keys) >= self.max_corroborating_sources:
                            break
                    else:
                        failed_attempts += 1
                        feedback = (
                            f"{val_res.failure_code.value if val_res.failure_code else 'REJECTED'}: "
                            f"{val_res.failure_detail}"
                        )
                else:
                    if len(passing_source_keys) >= self.max_corroborating_sources:
                        break
                    if src_key in probed_secondary_sources:
                        continue
                    probed_secondary_sources.add(src_key)
                    cand = self.extractor.extract(
                        slot=slot,
                        window=win,
                        must_not_cover=spec.must_not_cover,
                        prior_feedback=None,
                    )
                    if cand is None:
                        continue
                    val_res = self.validator.validate(
                        slot=slot,
                        candidate=cand,
                        jurisdiction_iso=dossier.canonical_iso2,
                        min_pub_date=min_pub_date,
                        must_not_cover=spec.must_not_cover,
                    )
                    if val_res.passed:
                        attempted_candidates.append(cand)
                        passing_source_keys.add(src_key)
                        if len(passing_source_keys) >= self.max_corroborating_sources:
                            break

            candidates_by_slot[slot.slot_id] = attempted_candidates

        return self.compiler.compile_section(
            spec=spec,
            dossier=dossier,
            candidates_by_slot=candidates_by_slot,
            min_pub_date=min_pub_date,
        )

    def run_section(
        self,
        jurisdiction_code: str,
        spec: SubjectMapSpec,
        min_pub_date: str | None = None,
    ) -> ResolvedSectionDeliverable:
        """
        Execute `<country_iso> <report_section> <oldest_acceptable_pub_date>` end-to-end.
        """
        dossier = self.preflight_resolver.build_country_dossier(
            jurisdiction_code,
            min_pub_date=min_pub_date,
        )
        return self._run_section_with_dossier(dossier, spec, min_pub_date=min_pub_date)

    def run_sections(
        self,
        jurisdiction_code: str,
        specs: Sequence[SubjectMapSpec],
        min_pub_date: str | None = None,
    ) -> tuple[ResolvedSectionDeliverable, ...]:
        """
        Execute multiple Subject Map sections (e.g., all 8 FinCEN National Priorities or all 10
        full-report sections) sharing a single Step-0 `CountryPreflightDossier`.
        """
        dossier = self.preflight_resolver.build_country_dossier(
            jurisdiction_code,
            min_pub_date=min_pub_date,
        )
        return tuple(
            self._run_section_with_dossier(dossier, spec, min_pub_date=min_pub_date)
            for spec in specs
        )

    def run_country_dossier(
        self,
        jurisdiction_code: str,
        specs: Sequence[SubjectMapSpec],
        min_pub_date: str | None = None,
        dossier_title: str | None = None,
    ) -> ResolvedCountryDossierDeliverable:
        """
        Execute multiple Subject Map sections and compile a unified Country Risk Dossier
        with `Table 0: Executive Country Risk Rollup Matrix` and deduplicated master
        `Table B`, `Table C`, and `Table D` ledgers (`UD-026`, Milestone M12).
        """
        deliverables = self.run_sections(
            jurisdiction_code,
            specs=specs,
            min_pub_date=min_pub_date,
        )
        return compile_country_dossier(
            deliverables,
            dossier_title=dossier_title,
            min_pub_date=min_pub_date,
        )


def build_llm_components(
    mode: LlmExecutionMode | str,
    ledger_store: AuthorityLedgerStore,
    *,
    base_url: str,
    model: str,
    timeout_sec: int = 30,
) -> tuple[ClaimExtractor, FourGateValidator]:
    """
    Construct the `(ClaimExtractor, FourGateValidator)` pair for the chosen local-LLM mode:
      - `offline`: `DeterministicVerbatimClaimExtractor` + `RuleBasedEntailmentGuard` (0 LLM calls)
      - `judge-only`: `DeterministicVerbatimClaimExtractor` + `LocalOpenAIGrammarJudge` (Gate D)
      - `extract-and-judge`: `LocalOpenAIGrammarExtractor` + `LocalOpenAIGrammarJudge` (14B–32B JSON schema)
    """
    resolved_mode = mode if isinstance(mode, LlmExecutionMode) else LlmExecutionMode(mode)
    if resolved_mode == LlmExecutionMode.OFFLINE:
        return (
            DeterministicVerbatimClaimExtractor(),
            FourGateValidator(ledger_store=ledger_store, gate_d_judge=RuleBasedEntailmentGuard()),
        )
    if resolved_mode == LlmExecutionMode.JUDGE_ONLY:
        return (
            DeterministicVerbatimClaimExtractor(),
            FourGateValidator(
                ledger_store=ledger_store,
                gate_d_judge=LocalOpenAIGrammarJudge(
                    base_url=base_url,
                    model=model,
                    timeout_sec=timeout_sec,
                ),
            ),
        )
    return (
        LocalOpenAIGrammarExtractor(base_url=base_url, model=model, timeout_sec=timeout_sec),
        FourGateValidator(
            ledger_store=ledger_store,
            gate_d_judge=LocalOpenAIGrammarJudge(
                base_url=base_url,
                model=model,
                timeout_sec=timeout_sec,
            ),
        ),
    )
