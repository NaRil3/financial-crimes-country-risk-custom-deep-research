"""
4-Gate Deterministic + Local Small-LLM Validation Engine (`UD-001`, `LD-003`, `LD-013`).

Replaces the prose-writing phase with four explicit validation gates:
  - Gate A (Python): Authority Ledger tier, slot class, perspective lens, and `must_not_cover`
    negative scope fences (`D2_must_not_cover_zero`).
  - Gate B (Python): Exact whitespace-normalized verbatim substring anchor check inside
    `raw_source_body` + `C-03` numeric token grounding (prevents numeric hallucination).
  - Gate C (Python): Temporal cutoff (`STRICT_RECENCY` vs. `IN_FORCE_VERIFIED`) and
    document supersession verification.
  - Gate D (Deterministic Pre-Guard + Pluggable Local 14B–32B Grammar-Locked LLM Judge):
    Binary legal entailment rubric checking enacted-in-force status, entity scope, and
    explicit statutory absence (`PROVEN_ABSENCE` vs. search silence `UNPUBLISHED_GAP`).
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from dataclasses import dataclass
from enum import Enum
from typing import Protocol, Sequence

from fincrime_research.ledger.store import AuthorityLedgerStore
from fincrime_research.models import (
    AuthorityTier,
    JurisdictionLens,
    TemporalMode,
)
from fincrime_research.security import safe_urlopen, validate_http_url
from fincrime_research.specs.subject_map import MustNotCoverFence, SubjectSlotSpec

_WS_RE = re.compile(r"\s+")
# Multi-digit numbers, decimals, or percentages (e.g., '48,210', '14%', '6.93', '2025')
_NUMERIC_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_.-])\d[\d,]*(?:\.\d+)?%?(?![A-Za-z0-9_])")
_DRAFT_PROPOSAL_RE = re.compile(
    r"\b(?:draft\s+bill|proposed\s+bill|bill\s+before\s+parliament|consultation\s+paper|exposure\s+draft)\b",
    re.IGNORECASE,
)
EXPLICIT_ABSENCE_RE = re.compile(
    r"\b(?:no\s+standalone|does\s+not\s+exist|not\s+established|has\s+not\s+been\s+established|"
    r"has\s+not\s+enacted|no\s+central|prohibited|banned|lacks\s+any|not\s+publicly\s+accessible|"
    r"not\s+accessible\s+to\s+the\s+general\s+public|no\s+legal\s+framework|not\s+criminali[sz]ed|"
    r"no\s+clear\s+procedure)\b",
    re.IGNORECASE,
)
_EXPLICIT_ABSENCE_RE = EXPLICIT_ABSENCE_RE


class ValidationFailureCode(str, Enum):
    TIER_VIOLATION = "TIER_VIOLATION"
    CLASS_MISMATCH = "CLASS_MISMATCH"
    LENS_MISMATCH = "LENS_MISMATCH"
    SOURCE_ID_MISMATCH = "SOURCE_ID_MISMATCH"
    MUST_NOT_COVER_VIOLATION = "MUST_NOT_COVER_VIOLATION"
    VERBATIM_MISMATCH = "VERBATIM_MISMATCH"
    NUMERIC_UNGROUNDED = "NUMERIC_UNGROUNDED"
    SUPERSEDED_EVIDENCE = "SUPERSEDED_EVIDENCE"
    STALE_PUBLICATION_DATE = "STALE_PUBLICATION_DATE"
    MISSING_PUBLICATION_DATE = "MISSING_PUBLICATION_DATE"
    DRAFT_NOT_ENACTED = "DRAFT_NOT_ENACTED"
    SCOPE_INFLATION = "SCOPE_INFLATION"
    UNPROVEN_ABSENCE = "UNPROVEN_ABSENCE"


@dataclass(frozen=True)
class CandidateClaim:
    """Extracted atomic claim paired with its verbatim source span and snapshot metadata."""

    slot_id: str
    fact_claim: str
    verbatim_span: str
    raw_source_body: str
    evidence_id: str
    source_label: str
    location_anchor: str
    doc_date: str | None
    effective_as_of: str
    source_url: str | None = None
    pre_verified_source_id: str | None = None
    pre_verified_tier: AuthorityTier | None = None
    pre_verified_lens: JurisdictionLens | None = None
    is_superseded_doc: bool = False
    post_cutoff_verified: bool = False
    claim_polarity: str = "AFFIRMATIVE"  # 'AFFIRMATIVE' | 'PROVEN_ABSENCE'


@dataclass(frozen=True)
class GateDResult:
    passed: bool
    failure_code: ValidationFailureCode | None = None
    rationale: str = "PASS"


class GateDEntailmentJudge(Protocol):
    """Protocol for Gate D Binary Legal Entailment evaluation."""

    def evaluate(self, slot: SubjectSlotSpec, candidate: CandidateClaim) -> GateDResult: ...


class RuleBasedEntailmentGuard:
    """
    Deterministic legal entailment pre-guard (runs in `<0.2 ms` with zero LLM calls, and serves
    as the default offline judge when no local LLM server is attached):
      1. Rejects claims asserting active statutory/supervisory rules from spans describing
         unenacted draft bills or consultation papers (`DRAFT_NOT_ENACTED`), unless the claim
         explicitly discloses draft status.
      2. Enforces that `PROVEN_ABSENCE` claims cite spans containing explicit absence/negation
         language (`UNPROVEN_ABSENCE`) rather than inferring absence from silence.
    """

    def evaluate(self, slot: SubjectSlotSpec, candidate: CandidateClaim) -> GateDResult:
        span = candidate.verbatim_span
        claim_low = candidate.fact_claim.lower()

        if _DRAFT_PROPOSAL_RE.search(span) and "draft" not in claim_low and "proposed" not in claim_low:
            return GateDResult(
                passed=False,
                failure_code=ValidationFailureCode.DRAFT_NOT_ENACTED,
                rationale="Verbatim span refers to a draft/proposed measure not disclosed in fact_claim.",
            )

        if candidate.claim_polarity.upper() == "PROVEN_ABSENCE":
            if not _EXPLICIT_ABSENCE_RE.search(span):
                return GateDResult(
                    passed=False,
                    failure_code=ValidationFailureCode.UNPROVEN_ABSENCE,
                    rationale="PROVEN_ABSENCE claim requires explicit statutory/audit negation in verbatim_span.",
                )

        return GateDResult(passed=True, failure_code=None, rationale="ENTAILS")


class LocalOpenAIGrammarJudge:
    """
    Grammar-constrained OpenAI-compatible Gate D client for 14B–32B local models
    (`llama.cpp`, `vLLM`, `Ollama`) enforcing binary JSON rubric checks (`<= 4k` context).
    Runs `RuleBasedEntailmentGuard` first before making an HTTP call.
    """

    _JSON_SCHEMA = {
        "name": "gate_d_legal_entailment",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "enacted_or_disclosed": {"type": "boolean"},
                "entity_scope_matches": {"type": "boolean"},
                "absence_proven_if_negative": {"type": "boolean"},
                "short_reason": {"type": "string"},
            },
            "required": [
                "enacted_or_disclosed",
                "entity_scope_matches",
                "absence_proven_if_negative",
                "short_reason",
            ],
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
        self._pre_guard = RuleBasedEntailmentGuard()
        self.call_count = 0
        self.total_latency_ms = 0.0

    def evaluate(self, slot: SubjectSlotSpec, candidate: CandidateClaim) -> GateDResult:
        pre = self._pre_guard.evaluate(slot, candidate)
        if not pre.passed:
            return pre

        prompt = (
            f"Slot Requirement: {slot.description}\n"
            f"Claim Polarity: {candidate.claim_polarity}\n"
            f"Verbatim Source Span: {candidate.verbatim_span}\n"
            f"Candidate Fact Claim: {candidate.fact_claim}\n\n"
            "Evaluate strictly from the Verbatim Source Span:\n"
            "1. enacted_or_disclosed: True if the span describes an active/historical fact (not a draft bill masquerading as enacted law).\n"
            "2. entity_scope_matches: True if the claim does not inflate entity or geographic scope beyond the span.\n"
            "3. absence_proven_if_negative: True if polarity is AFFIRMATIVE, OR if polarity is PROVEN_ABSENCE and the span explicitly states the absence."
        )
        payload = json.dumps(
            {
                "model": self.model,
                "temperature": 0.0,
                "max_tokens": 140,
                "response_format": {"type": "json_schema", "json_schema": self._JSON_SCHEMA},
                "messages": [
                    {
                        "role": "system",
                        "content": "You are a strict financial-crimes legal entailment auditor. Respond with JSON only.",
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

        verdict = json.loads(body["choices"][0]["message"]["content"])
        if not verdict["enacted_or_disclosed"]:
            return GateDResult(False, ValidationFailureCode.DRAFT_NOT_ENACTED, verdict["short_reason"])
        if not verdict["entity_scope_matches"]:
            return GateDResult(False, ValidationFailureCode.SCOPE_INFLATION, verdict["short_reason"])
        if not verdict["absence_proven_if_negative"]:
            return GateDResult(False, ValidationFailureCode.UNPROVEN_ABSENCE, verdict["short_reason"])
        return GateDResult(True, None, "LLM_ENTAILS")


@dataclass(frozen=True)
class FourGateValidationResult:
    passed: bool
    resolved_tier: AuthorityTier | None
    resolved_lens: JurisdictionLens | None
    gate_badges: tuple[str, ...]
    failure_code: ValidationFailureCode | None = None
    failure_detail: str | None = None
    resolved_source_id: str | None = None


def normalize_whitespace(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _extract_numeric_tokens(text: str) -> set[str]:
    """Normalize commas in multi-digit numbers (`'48,210'` -> `'48210'`) for `C-03` grounding."""
    tokens: set[str] = set()
    for m in _NUMERIC_TOKEN_RE.finditer(text):
        tok = m.group(0).replace(",", "")
        # Ignore single-digit list bullets ('1', '2') while checking 2+ digit figures, decimals & %
        if len(tok) >= 2 or "%" in tok or "." in tok:
            tokens.add(tok)
    return tokens


class FourGateValidator:
    """Executes Gates A, B, C, and D against a `CandidateClaim`."""

    def __init__(
        self,
        ledger_store: AuthorityLedgerStore,
        gate_d_judge: GateDEntailmentJudge | None = None,
    ) -> None:
        self.ledger_store = ledger_store
        self.gate_d_judge = gate_d_judge or RuleBasedEntailmentGuard()
        self._validation_cache: dict[tuple[object, ...], FourGateValidationResult] = {}

    def validate(
        self,
        slot: SubjectSlotSpec,
        candidate: CandidateClaim,
        jurisdiction_iso: str,
        min_pub_date: str | None = None,
        must_not_cover: Sequence[MustNotCoverFence] = (),
    ) -> FourGateValidationResult:
        cache_key = (
            slot,
            candidate,
            jurisdiction_iso.upper(),
            min_pub_date or "",
            tuple(must_not_cover),
        )
        cached = self._validation_cache.get(cache_key)
        if cached is not None:
            return cached

        result = self._validate_uncached(
            slot=slot,
            candidate=candidate,
            jurisdiction_iso=jurisdiction_iso,
            min_pub_date=min_pub_date,
            must_not_cover=must_not_cover,
        )
        self._validation_cache[cache_key] = result
        return result

    def _validate_uncached(
        self,
        slot: SubjectSlotSpec,
        candidate: CandidateClaim,
        jurisdiction_iso: str,
        min_pub_date: str | None = None,
        must_not_cover: Sequence[MustNotCoverFence] = (),
    ) -> FourGateValidationResult:
        badges: list[str] = []

        # --- Gate A: Authority Tier, Allowed Slot Class & `must_not_cover` Scope Fence ---
        for fence in must_not_cover:
            for pat in fence.forbidden_patterns:
                if re.search(pat, candidate.fact_claim, flags=re.IGNORECASE):
                    return FourGateValidationResult(
                        passed=False,
                        resolved_tier=None,
                        resolved_lens=None,
                        gate_badges=tuple(badges),
                        failure_code=ValidationFailureCode.MUST_NOT_COVER_VIOLATION,
                        failure_detail=(
                            f"Claim matched must_not_cover fence '{fence.fence_id}' "
                            f"(belongs to '{fence.belongs_to}')."
                        ),
                    )

        if candidate.pre_verified_tier is not None and candidate.source_url is None:
            if not candidate.pre_verified_tier.satisfies(slot.minimum_tier):
                return FourGateValidationResult(
                    passed=False,
                    resolved_tier=candidate.pre_verified_tier,
                    resolved_lens=candidate.pre_verified_lens,
                    gate_badges=tuple(badges),
                    failure_code=ValidationFailureCode.TIER_VIOLATION,
                    failure_detail=f"Tier {int(candidate.pre_verified_tier)} below slot minimum T{int(slot.minimum_tier)}.",
                )
            resolved_tier = candidate.pre_verified_tier
            resolved_lens = candidate.pre_verified_lens or JurisdictionLens.GLOBAL_MULTILATERAL
            resolved_source_id = candidate.pre_verified_source_id
        else:
            ga = self.ledger_store.validate_gate_a(
                candidate.source_url or "",
                minimum_tier=slot.minimum_tier,
                slot_class=slot.slot_class,
                jurisdiction_iso=jurisdiction_iso,
            )
            if not ga.passed:
                code = (
                    ValidationFailureCode.CLASS_MISMATCH
                    if ga.failure_code and "CLASS" in ga.failure_code.value
                    else ValidationFailureCode.TIER_VIOLATION
                )
                return FourGateValidationResult(
                    passed=False,
                    resolved_tier=ga.tier,
                    resolved_lens=ga.lens,
                    gate_badges=tuple(badges),
                    failure_code=code,
                    failure_detail=f"Gate A rejected '{ga.normalized_host}': {ga.failure_code.value if ga.failure_code else 'UNKNOWN'}",
                )
            resolved_tier = ga.tier
            resolved_lens = ga.lens
            resolved_source_id = candidate.pre_verified_source_id or ga.source_id

        if slot.allowed_lenses and (resolved_lens is None or resolved_lens not in slot.allowed_lenses):
            allowed_str = ", ".join(sorted(x.value for x in slot.allowed_lenses))
            return FourGateValidationResult(
                passed=False,
                resolved_tier=resolved_tier,
                resolved_lens=resolved_lens,
                gate_badges=tuple(badges),
                failure_code=ValidationFailureCode.LENS_MISMATCH,
                failure_detail=(
                    f"Source lens '{resolved_lens.value if resolved_lens else 'NONE'}' not in "
                    f"slot allowed_lenses [{allowed_str}]."
                ),
            )

        if slot.allowed_source_ids and (
            resolved_source_id is None or resolved_source_id.upper() not in slot.allowed_source_ids
        ):
            allowed_src_str = ", ".join(sorted(slot.allowed_source_ids))
            return FourGateValidationResult(
                passed=False,
                resolved_tier=resolved_tier,
                resolved_lens=resolved_lens,
                gate_badges=tuple(badges),
                failure_code=ValidationFailureCode.SOURCE_ID_MISMATCH,
                failure_detail=(
                    f"Source ID '{resolved_source_id or 'NONE'}' not in "
                    f"slot allowed_source_ids [{allowed_src_str}]."
                ),
            )

        badges.append(f"A:T{int(resolved_tier) if resolved_tier else '?'}")

        # --- Gate B: Exact Verbatim Substring & `C-03` Numeric Grounding ---
        norm_span = normalize_whitespace(candidate.verbatim_span)
        norm_body = normalize_whitespace(candidate.raw_source_body)
        if not norm_span or norm_span not in norm_body:
            return FourGateValidationResult(
                passed=False,
                resolved_tier=resolved_tier,
                resolved_lens=resolved_lens,
                gate_badges=tuple(badges),
                failure_code=ValidationFailureCode.VERBATIM_MISMATCH,
                failure_detail="verbatim_span is not an exact whitespace-normalized substring of raw_source_body.",
            )

        claim_nums = _extract_numeric_tokens(candidate.fact_claim)
        grounded_nums = _extract_numeric_tokens(candidate.verbatim_span)
        if candidate.doc_date:
            grounded_nums |= _extract_numeric_tokens(candidate.doc_date)
        ungrounded = claim_nums - grounded_nums
        if ungrounded:
            return FourGateValidationResult(
                passed=False,
                resolved_tier=resolved_tier,
                resolved_lens=resolved_lens,
                gate_badges=tuple(badges),
                failure_code=ValidationFailureCode.NUMERIC_UNGROUNDED,
                failure_detail=f"Numeric tokens in claim missing from verbatim_span (C-03): {sorted(ungrounded)}",
            )
        badges.append("B:VERBATIM")

        # --- Gate C: Temporal Cutoff & Supersession ---
        if candidate.is_superseded_doc:
            return FourGateValidationResult(
                passed=False,
                resolved_tier=resolved_tier,
                resolved_lens=resolved_lens,
                gate_badges=tuple(badges),
                failure_code=ValidationFailureCode.SUPERSEDED_EVIDENCE,
                failure_detail="Source document/chunk is marked superseded by a newer vintage or follow-up.",
            )

        if min_pub_date:
            cutoff = min_pub_date.strip()[:10]
            if not candidate.doc_date:
                return FourGateValidationResult(
                    passed=False,
                    resolved_tier=resolved_tier,
                    resolved_lens=resolved_lens,
                    gate_badges=tuple(badges),
                    failure_code=ValidationFailureCode.MISSING_PUBLICATION_DATE,
                    failure_detail="Publication date required when min_pub_date cutoff is active.",
                )
            doc_dt = candidate.doc_date.strip()[:10]
            # Compare YYYY or YYYY-MM or YYYY-MM-DD at matching prefix granularity
            cmp_len = min(len(doc_dt), len(cutoff))
            is_older = doc_dt[:cmp_len] < cutoff[:cmp_len]
            if is_older:
                if slot.temporal_mode == TemporalMode.STRICT_RECENCY or not candidate.post_cutoff_verified:
                    return FourGateValidationResult(
                        passed=False,
                        resolved_tier=resolved_tier,
                        resolved_lens=resolved_lens,
                        gate_badges=tuple(badges),
                        failure_code=ValidationFailureCode.STALE_PUBLICATION_DATE,
                        failure_detail=(
                            f"Document date '{candidate.doc_date}' predates cutoff '{min_pub_date}' "
                            f"(mode={slot.temporal_mode.value}, post_cutoff_verified={candidate.post_cutoff_verified})."
                        ),
                    )
        badges.append("C:ACTIVE")

        # --- Gate D: Binary Legal Entailment ---
        gd = self.gate_d_judge.evaluate(slot, candidate)
        if not gd.passed:
            return FourGateValidationResult(
                passed=False,
                resolved_tier=resolved_tier,
                resolved_lens=resolved_lens,
                gate_badges=tuple(badges),
                failure_code=gd.failure_code,
                failure_detail=gd.rationale,
            )
        badges.append(f"D:{gd.rationale}")

        return FourGateValidationResult(
            passed=True,
            resolved_tier=resolved_tier,
            resolved_lens=resolved_lens,
            gate_badges=tuple(badges),
            resolved_source_id=resolved_source_id,
        )
