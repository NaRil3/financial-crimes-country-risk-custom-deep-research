"""
Deterministic Run-to-Run Country Dossier Risk Delta Engine (`UD-030`, Milestone M17).

Compares two persisted `AuditSpineStore` runs (`base` vs. `target`) or two portable JSON Audit
Bundles (`AuditBundleSnapshot`) for a jurisdiction and compiles prose-free interlocked Markdown
delta tables (`UD-001`, `UD-002`):
  - `Table Δ0: Executive Section Drift Summary`
  - `Table ΔA: Material Slot & Risk Delta Matrix`
  - `Table ΔB: Added, Superseded & Removed Evidence Anchors`

Domain-specific parsers deterministically classify:
  1. FATF Consolidated Rating upgrades/downgrades (`NC < PC < LC < C`, `LE < ME < SE < HE`).
  2. FATF Plenary Grey/Black-List & membership suspension transitions (`Slot S2.01`).
  3. Structured Risk & Governance Index score movements (`HIGHER_IS_HIGHER_RISK` vs.
     `HIGHER_IS_LOWER_RISK` risk-direction polarity).
  4. Sanctions regime & FinCEN advisory additions, removals, and designation count updates.
  5. Verdict transitions (`UNPUBLISHED_GAP -> RESOLVED`, `RESOLVED -> CONTESTED`,
     `RESOLVED -> PROVEN_ABSENCE`), `[WEB_DELTA_REQUIRED]` flag changes, and `EV-*` supersession.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hmac
import json
import re
from typing import TYPE_CHECKING, Any, Mapping

from fincrime_research.models import ProvenanceRelation, SlotVerdict
from fincrime_research.validation.audit_bundle import (
    AuditBundleSnapshot,
    build_audit_bundle_from_spine,
    parse_evidence_ids_display,
)
from fincrime_research.validation.audit_spine import AuditRunRecord, AuditSpineStore, PersistedAtomicClaim

if TYPE_CHECKING:
    from fincrime_research.specs.subject_map import SubjectMapSpec

_FATF_RATING_RE = re.compile(r"\bRated\s+(NC|PC|LC|C|LE|ME|SE|HE)\s+on\s+(R\.\d+|IO\.\d+)\b")
_FATF_TECH_ORDINAL: dict[str, int] = {"NC": 0, "PC": 1, "LC": 2, "C": 3}
_FATF_EFF_ORDINAL: dict[str, int] = {"LE": 0, "ME": 1, "SE": 2, "HE": 3}

_INDEX_SCORE_RE = re.compile(
    r"^(?P<label>.+?)\s+score:\s+(?P<val>-?\d+(?:\.\d+)?)\s*/\s*(?P<scale>-?\d+(?:\.\d+)?)\s*"
    r"\((?P<vintage>\d{4})\s+vintage,\s*(?P<polarity>HIGHER_IS_HIGHER_RISK|HIGHER_IS_LOWER_RISK)\)",
    re.IGNORECASE,
)

_DESIGNATION_COUNT_RE = re.compile(
    r"\b(\d+)\s+(?:active\s+|unique\s+|consolidated\s+)?"
    r"(?:designations?|sanctioned\s+(?:individuals|entities|entries|targets)|"
    r"designated\s+(?:persons|entities|individuals))\b",
    re.IGNORECASE,
)

_WEB_DELTA_TAG_RE = re.compile(r"\s*\[WEB_DELTA_REQUIRED:[^\]]*\]")

_SANCTIONS_SLOT_TOKENS: tuple[str, ...] = (
    "sanction",
    "ofac",
    "ofsi",
    "unsc",
    "fincen_adv",
    "fincen_311",
    "special_measure",
    "advisory",
    "designation",
)


class RiskDirection(str, Enum):
    """Directional compliance/financial-crime risk classification for a slot transition."""

    RISK_INCREASED = "RISK_INCREASED"
    RISK_DECREASED = "RISK_DECREASED"
    COVERAGE_EXPANDED = "COVERAGE_EXPANDED"
    COVERAGE_REGRESSED = "COVERAGE_REGRESSED"
    NEUTRAL_REFRESH = "NEUTRAL_REFRESH"
    UNCHANGED = "UNCHANGED"


class SlotChangeKind(str, Enum):
    """Fine-grained deterministic classification of what changed on `(section_id, slot_id)`."""

    UNCHANGED = "UNCHANGED"
    FATF_RATING_UPGRADE = "FATF_RATING_UPGRADE"
    FATF_RATING_DOWNGRADE = "FATF_RATING_DOWNGRADE"
    FATF_MONITORING_ESCALATED = "FATF_MONITORING_ESCALATED"
    FATF_MONITORING_EXITED = "FATF_MONITORING_EXITED"
    FATF_MONITORING_CHANGED = "FATF_MONITORING_CHANGED"
    INDEX_SCORE_WORSENED = "INDEX_SCORE_WORSENED"
    INDEX_SCORE_IMPROVED = "INDEX_SCORE_IMPROVED"
    INDEX_VINTAGE_UNCHANGED_SCORE = "INDEX_VINTAGE_UNCHANGED_SCORE"
    SANCTIONS_OR_ADVISORY_ADDED = "SANCTIONS_OR_ADVISORY_ADDED"
    SANCTIONS_OR_ADVISORY_REMOVED = "SANCTIONS_OR_ADVISORY_REMOVED"
    SANCTIONS_OR_ADVISORY_UPDATED = "SANCTIONS_OR_ADVISORY_UPDATED"
    NEW_CONTRADICTION = "NEW_CONTRADICTION"
    CONTRADICTION_RESOLVED = "CONTRADICTION_RESOLVED"
    GAP_RESOLVED = "GAP_RESOLVED"
    COVERAGE_REGRESSED = "COVERAGE_REGRESSED"
    VERDICT_TRANSITION = "VERDICT_TRANSITION"
    WEB_DELTA_FLAG_CHANGED = "WEB_DELTA_FLAG_CHANGED"
    CLAIM_UPDATED = "CLAIM_UPDATED"
    EVIDENCE_REFRESHED = "EVIDENCE_REFRESHED"
    SLOT_ACTIVATED = "SLOT_ACTIVATED"
    SLOT_DEACTIVATED = "SLOT_DEACTIVATED"


@dataclass(frozen=True)
class SectionDeltaSummaryRow:
    """Per-section drift rollup row (`Table Δ0: Executive Section Drift Summary`)."""

    section_id: str
    section_title: str
    compared_slots: int
    changed_slots: int
    unchanged_slots: int
    risk_increased_count: int
    risk_decreased_count: int
    coverage_expanded_count: int
    coverage_regressed_count: int
    neutral_refresh_count: int


@dataclass(frozen=True)
class SlotRiskDeltaRow:
    """Material slot-level delta row (`Table ΔA: Material Slot & Risk Delta Matrix`)."""

    section_id: str
    slot_id: str
    required_subject: str
    change_kind: SlotChangeKind
    risk_direction: RiskDirection
    base_verdict: str
    target_verdict: str
    metric_or_status_delta: str
    added_evidence_ids: tuple[str, ...]
    removed_evidence_ids: tuple[str, ...]
    superseded_evidence_ids: tuple[str, ...]
    base_claim: str
    target_claim: str


@dataclass(frozen=True)
class EvidenceAnchorDeltaRow:
    """Evidence anchor churn/supersession row (`Table ΔB: Added, Superseded & Removed Evidence Anchors`)."""

    delta_status: str  # ADDED | SUPERSEDED | REMOVED
    evidence_id: str
    replaced_by_evidence_id: str | None
    source_and_tier: str
    doc_date: str
    location_anchor: str


@dataclass(frozen=True)
class DossierDiffDeliverable:
    """
    Prose-free interlocked Markdown & JSON deliverable summarizing all run-to-run changes
    between `base_run` and `target_run` (`UD-001`, `UD-002`, `UD-030`).
    """

    jurisdiction_label: str
    base_run: AuditRunRecord
    target_run: AuditRunRecord
    identical_deliverable_sha256: bool
    total_compared_slots: int
    unchanged_slot_count: int
    section_summaries: tuple[SectionDeltaSummaryRow, ...]
    slot_deltas: tuple[SlotRiskDeltaRow, ...]
    evidence_deltas: tuple[EvidenceAnchorDeltaRow, ...]

    def to_markdown(self) -> str:
        """Render prose-free interlocked Markdown delta tables (`Table Δ0`, `Table ΔA`, `Table ΔB`)."""
        sha_note = (
            "IDENTICAL (`deliverable_sha256` match)"
            if self.identical_deliverable_sha256
            else f"`{self.base_run.deliverable_sha256[:12]}` -> `{self.target_run.deliverable_sha256[:12]}`"
        )
        lines = [
            f"# Country Risk Dossier Delta Report — `{self.jurisdiction_label}`",
            "",
            (
                f"*Base Run: `{self.base_run.run_id}` (`{self.base_run.created_at}`) -> "
                f"Target Run: `{self.target_run.run_id}` (`{self.target_run.created_at}`) · "
                f"Digest Drift: {sha_note}*"
            ),
            "",
            "## Table Δ0: Executive Section Drift Summary",
            (
                "| Section ID | Section Title | Compared Slots | Changed | Unchanged | "
                "RISK_INCREASED | RISK_DECREASED | COVERAGE_EXPANDED | COVERAGE_REGRESSED | NEUTRAL_REFRESH |"
            ),
            "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]

        tot_comp = 0
        tot_chg = 0
        tot_unchg = 0
        tot_inc = 0
        tot_dec = 0
        tot_exp = 0
        tot_reg = 0
        tot_neu = 0

        for s in self.section_summaries:
            tot_comp += s.compared_slots
            tot_chg += s.changed_slots
            tot_unchg += s.unchanged_slots
            tot_inc += s.risk_increased_count
            tot_dec += s.risk_decreased_count
            tot_exp += s.coverage_expanded_count
            tot_reg += s.coverage_regressed_count
            tot_neu += s.neutral_refresh_count
            t_esc = s.section_title.replace("|", "\\|")
            lines.append(
                f"| `{s.section_id}` | {t_esc} | `{s.compared_slots}` | `{s.changed_slots}` | "
                f"`{s.unchanged_slots}` | `{s.risk_increased_count}` | `{s.risk_decreased_count}` | "
                f"`{s.coverage_expanded_count}` | `{s.coverage_regressed_count}` | `{s.neutral_refresh_count}` |"
            )

        lines.append(
            f"| **`DOSSIER_TOTAL`** | **All Compared Sections (`{len(self.section_summaries)}`)** | "
            f"**`{tot_comp}`** | **`{tot_chg}`** | **`{tot_unchg}`** | **`{tot_inc}`** | "
            f"**`{tot_dec}`** | **`{tot_exp}`** | **`{tot_reg}`** | **`{tot_neu}`** |"
        )

        lines.extend(
            [
                "",
                "## Table ΔA: Material Slot & Risk Delta Matrix",
                (
                    "| Section :: Slot ID | Change Kind | Risk Direction | Verdict (`Base -> Target`) | "
                    "Metric / Status Delta | Evidence Delta | Target Fact Claim |"
                ),
                "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )

        if not self.slot_deltas:
            lines.append(
                "| `NONE` | `UNCHANGED` | `UNCHANGED` | `—` | "
                "Zero slot-level differences detected across compared runs. | `—` | `—` |"
            )
        else:
            for d in self.slot_deltas:
                ev_parts: list[str] = []
                if d.added_evidence_ids:
                    ev_parts.append("+" + ", +".join(f"`{e}`" for e in d.added_evidence_ids))
                if d.superseded_evidence_ids:
                    ev_parts.append(
                        "supersedes " + ", ".join(f"`{e}`" for e in d.superseded_evidence_ids)
                    )
                non_sup_removed = [
                    e for e in d.removed_evidence_ids if e not in d.superseded_evidence_ids
                ]
                if non_sup_removed:
                    ev_parts.append("-" + ", -".join(f"`{e}`" for e in non_sup_removed))
                ev_disp = "; ".join(ev_parts) if ev_parts else "`—`"

                met_esc = d.metric_or_status_delta.replace("|", "\\|")
                clm_esc = d.target_claim.replace("|", "\\|")
                lines.append(
                    f"| `{d.section_id}::{d.slot_id}` | `{d.change_kind.value}` | "
                    f"`{d.risk_direction.value}` | `{d.base_verdict} -> {d.target_verdict}` | "
                    f"{met_esc} | {ev_disp} | {clm_esc} |"
                )

        if self.evidence_deltas:
            lines.extend(
                [
                    "",
                    "## Table ΔB: Added, Superseded & Removed Evidence Anchors",
                    "| Status | Evidence ID | Replaced By | Source & Tier | Doc Date | Location Anchor |",
                    "| :--- | :--- | :--- | :--- | :--- | :--- |",
                ]
            )
            for ev in self.evidence_deltas:
                rep_disp = f"`{ev.replaced_by_evidence_id}`" if ev.replaced_by_evidence_id else "—"
                src_esc = ev.source_and_tier.replace("|", "\\|")
                anc_esc = ev.location_anchor.replace("|", "\\|")
                lines.append(
                    f"| `{ev.delta_status}` | `{ev.evidence_id}` | {rep_disp} | "
                    f"{src_esc} | `{ev.doc_date}` | `{anc_esc}` |"
                )

        return "\n".join(lines) + "\n"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "fincrime_dossier_diff.v1",
            "jurisdiction_label": self.jurisdiction_label,
            "identical_deliverable_sha256": self.identical_deliverable_sha256,
            "total_compared_slots": self.total_compared_slots,
            "changed_slot_count": len(self.slot_deltas),
            "unchanged_slot_count": self.unchanged_slot_count,
            "base_run": {
                "run_id": self.base_run.run_id,
                "created_at": self.base_run.created_at,
                "min_pub_date": self.base_run.min_pub_date,
                "llm_mode": self.base_run.llm_mode,
                "deliverable_sha256": self.base_run.deliverable_sha256,
            },
            "target_run": {
                "run_id": self.target_run.run_id,
                "created_at": self.target_run.created_at,
                "min_pub_date": self.target_run.min_pub_date,
                "llm_mode": self.target_run.llm_mode,
                "deliverable_sha256": self.target_run.deliverable_sha256,
            },
            "section_summaries": [
                {
                    "section_id": s.section_id,
                    "section_title": s.section_title,
                    "compared_slots": s.compared_slots,
                    "changed_slots": s.changed_slots,
                    "unchanged_slots": s.unchanged_slots,
                    "risk_increased_count": s.risk_increased_count,
                    "risk_decreased_count": s.risk_decreased_count,
                    "coverage_expanded_count": s.coverage_expanded_count,
                    "coverage_regressed_count": s.coverage_regressed_count,
                    "neutral_refresh_count": s.neutral_refresh_count,
                }
                for s in self.section_summaries
            ],
            "slot_deltas": [
                {
                    "section_id": d.section_id,
                    "slot_id": d.slot_id,
                    "required_subject": d.required_subject,
                    "change_kind": d.change_kind.value,
                    "risk_direction": d.risk_direction.value,
                    "base_verdict": d.base_verdict,
                    "target_verdict": d.target_verdict,
                    "metric_or_status_delta": d.metric_or_status_delta,
                    "added_evidence_ids": list(d.added_evidence_ids),
                    "removed_evidence_ids": list(d.removed_evidence_ids),
                    "superseded_evidence_ids": list(d.superseded_evidence_ids),
                    "base_claim": d.base_claim,
                    "target_claim": d.target_claim,
                }
                for d in self.slot_deltas
            ],
            "evidence_deltas": [
                {
                    "delta_status": e.delta_status,
                    "evidence_id": e.evidence_id,
                    "replaced_by_evidence_id": e.replaced_by_evidence_id,
                    "source_and_tier": e.source_and_tier,
                    "doc_date": e.doc_date,
                    "location_anchor": e.location_anchor,
                }
                for e in self.evidence_deltas
            ],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False) + "\n"


def _parse_fatf_monitoring_posture(slot_id: str, claim_text: str) -> tuple[str, int] | None:
    """
    Parse FATF Plenary Grey/Black-List posture into `(status_code, severity_rank)` where
    `NOT_LISTED (0) < INCREASED_MONITORING / MEMBERSHIP_SUSPENDED (2) < HIGH_RISK_CALL_FOR_ACTION (3)`.
    """
    low = claim_text.strip().lower()
    is_mon_slot = slot_id == "fatf_monitoring_status"
    if low.startswith("not listed on fatf") or "not listed on fatf high-risk" in low:
        return ("NOT_LISTED", 0)
    if "fatf membership of" in low and "suspended" in low:
        return ("MEMBERSHIP_SUSPENDED", 2)
    if "listed on fatf high-risk" in low or (
        is_mon_slot and "high-risk jurisdictions subject to a call for action" in low
    ):
        return ("HIGH_RISK_CALL_FOR_ACTION", 3)
    if "listed on fatf jurisdictions under increased monitoring" in low or (
        is_mon_slot and "under increased monitoring" in low and not low.startswith("not listed")
    ):
        return ("INCREASED_MONITORING", 2)
    return None


def _is_sanctions_or_advisory_claim(claim: PersistedAtomicClaim) -> bool:
    if claim.claim_class == "sanctions_designation":
        return True
    sid_low = claim.slot_id.lower()
    return any(tok in sid_low for tok in _SANCTIONS_SLOT_TOKENS)


def _classify_pair_delta(
    base: PersistedAtomicClaim | None,
    target: PersistedAtomicClaim | None,
    superseded_by_map: Mapping[str, str],
) -> SlotRiskDeltaRow | None:
    """Classify the delta between `base` and `target` on one `(section_id, slot_id)` pair."""
    if base is None and target is None:
        return None

    if base is None and target is not None:
        t_cited, t_sup = parse_evidence_ids_display(target.evidence_ids_display)
        is_sanc = _is_sanctions_or_advisory_claim(target)
        if is_sanc and target.verdict == SlotVerdict.RESOLVED:
            kind = SlotChangeKind.SANCTIONS_OR_ADVISORY_ADDED
            direction = RiskDirection.RISK_INCREASED
        elif target.verdict == SlotVerdict.CONTESTED:
            kind = SlotChangeKind.NEW_CONTRADICTION
            direction = RiskDirection.RISK_INCREASED
        elif target.verdict in (SlotVerdict.RESOLVED, SlotVerdict.PROVEN_ABSENCE):
            kind = SlotChangeKind.SLOT_ACTIVATED
            direction = RiskDirection.COVERAGE_EXPANDED
        else:
            kind = SlotChangeKind.SLOT_ACTIVATED
            direction = RiskDirection.NEUTRAL_REFRESH
        return SlotRiskDeltaRow(
            section_id=target.section_id,
            slot_id=target.slot_id,
            required_subject=target.required_subject,
            change_kind=kind,
            risk_direction=direction,
            base_verdict="INACTIVE",
            target_verdict=target.verdict.value,
            metric_or_status_delta=f"Slot activated -> {target.verdict.value}",
            added_evidence_ids=t_cited,
            removed_evidence_ids=(),
            superseded_evidence_ids=t_sup,
            base_claim="—",
            target_claim=target.validated_fact_claim,
        )

    if base is not None and target is None:
        b_cited, _ = parse_evidence_ids_display(base.evidence_ids_display)
        sup = tuple(e for e in b_cited if e in superseded_by_map)
        return SlotRiskDeltaRow(
            section_id=base.section_id,
            slot_id=base.slot_id,
            required_subject=base.required_subject,
            change_kind=SlotChangeKind.SLOT_DEACTIVATED,
            risk_direction=RiskDirection.COVERAGE_REGRESSED,
            base_verdict=base.verdict.value,
            target_verdict="INACTIVE",
            metric_or_status_delta=f"Slot deactivated ({base.verdict.value} -> INACTIVE)",
            added_evidence_ids=(),
            removed_evidence_ids=b_cited,
            superseded_evidence_ids=sup,
            base_claim=base.validated_fact_claim,
            target_claim="—",
        )

    # Both `base` and `target` are non-None
    if base is None or target is None:
        return None

    b_cited, _ = parse_evidence_ids_display(base.evidence_ids_display)
    t_cited, t_inline_sup = parse_evidence_ids_display(target.evidence_ids_display)

    b_set = set(b_cited)
    t_set = set(t_cited)
    added_evs = tuple(e for e in t_cited if e not in b_set)
    removed_evs = tuple(e for e in b_cited if e not in t_set)
    sup_evs_list: list[str] = [e for e in removed_evs if e in superseded_by_map]
    for inline_s in t_inline_sup:
        if inline_s in b_set and inline_s not in sup_evs_list:
            sup_evs_list.append(inline_s)
    sup_evs = tuple(sup_evs_list)

    same_verdict = base.verdict == target.verdict
    same_claim = base.validated_fact_claim == target.validated_fact_claim
    same_evs = b_cited == t_cited
    same_as_of = base.effective_as_of == target.effective_as_of

    if same_verdict and same_claim and same_evs and same_as_of:
        return None

    # 1. Domain-specific: FATF Plenary Monitoring Status (`Slot S2.01`)
    b_mon = _parse_fatf_monitoring_posture(base.slot_id, base.validated_fact_claim)
    t_mon = _parse_fatf_monitoring_posture(target.slot_id, target.validated_fact_claim)
    if b_mon is not None and t_mon is not None and b_mon[0] != t_mon[0]:
        if t_mon[1] > b_mon[1]:
            kind = SlotChangeKind.FATF_MONITORING_ESCALATED
            direction = RiskDirection.RISK_INCREASED
        elif t_mon[1] < b_mon[1]:
            kind = SlotChangeKind.FATF_MONITORING_EXITED
            direction = RiskDirection.RISK_DECREASED
        else:
            kind = SlotChangeKind.FATF_MONITORING_CHANGED
            direction = RiskDirection.NEUTRAL_REFRESH
        return SlotRiskDeltaRow(
            section_id=target.section_id,
            slot_id=target.slot_id,
            required_subject=target.required_subject,
            change_kind=kind,
            risk_direction=direction,
            base_verdict=base.verdict.value,
            target_verdict=target.verdict.value,
            metric_or_status_delta=f"FATF Plenary: {b_mon[0]} -> {t_mon[0]}",
            added_evidence_ids=added_evs,
            removed_evidence_ids=removed_evs,
            superseded_evidence_ids=sup_evs,
            base_claim=base.validated_fact_claim,
            target_claim=target.validated_fact_claim,
        )

    # 2. Domain-specific: FATF Consolidated Rating (`NC/PC/LC/C` or `LE/ME/SE/HE`)
    b_fatf = _FATF_RATING_RE.search(base.validated_fact_claim)
    t_fatf = _FATF_RATING_RE.search(target.validated_fact_claim)
    if b_fatf and t_fatf and b_fatf.group(2) == t_fatf.group(2):
        b_rat, metric = b_fatf.group(1), b_fatf.group(2)
        t_rat = t_fatf.group(1)
        scale = _FATF_TECH_ORDINAL if b_rat in _FATF_TECH_ORDINAL else _FATF_EFF_ORDINAL
        if b_rat in scale and t_rat in scale and b_rat != t_rat:
            upgraded = scale[t_rat] > scale[b_rat]
            kind = (
                SlotChangeKind.FATF_RATING_UPGRADE
                if upgraded
                else SlotChangeKind.FATF_RATING_DOWNGRADE
            )
            direction = RiskDirection.RISK_DECREASED if upgraded else RiskDirection.RISK_INCREASED
            lbl = "upgrade" if upgraded else "downgrade"
            return SlotRiskDeltaRow(
                section_id=target.section_id,
                slot_id=target.slot_id,
                required_subject=target.required_subject,
                change_kind=kind,
                risk_direction=direction,
                base_verdict=base.verdict.value,
                target_verdict=target.verdict.value,
                metric_or_status_delta=f"{metric}: {b_rat} -> {t_rat} ({lbl})",
                added_evidence_ids=added_evs,
                removed_evidence_ids=removed_evs,
                superseded_evidence_ids=sup_evs,
                base_claim=base.validated_fact_claim,
                target_claim=target.validated_fact_claim,
            )

    # 3. Domain-specific: Structured Risk & Governance Index Observations
    b_idx = _INDEX_SCORE_RE.match(base.validated_fact_claim)
    t_idx = _INDEX_SCORE_RE.match(target.validated_fact_claim)
    if b_idx and t_idx:
        label = t_idx.group("label").strip()
        b_val = float(b_idx.group("val"))
        t_val = float(t_idx.group("val"))
        b_yr = b_idx.group("vintage")
        t_yr = t_idx.group("vintage")
        pol = t_idx.group("polarity").upper()
        delta_val = t_val - b_val
        if abs(delta_val) >= 1e-6:
            worsened = (delta_val > 0.0) if pol == "HIGHER_IS_HIGHER_RISK" else (delta_val < 0.0)
            kind = (
                SlotChangeKind.INDEX_SCORE_WORSENED
                if worsened
                else SlotChangeKind.INDEX_SCORE_IMPROVED
            )
            direction = RiskDirection.RISK_INCREASED if worsened else RiskDirection.RISK_DECREASED
            summary = f"{label}: {b_val:.2f} ({b_yr}) -> {t_val:.2f} ({t_yr}) [Δ {delta_val:+.2f}, {pol}]"
        else:
            kind = SlotChangeKind.INDEX_VINTAGE_UNCHANGED_SCORE
            direction = RiskDirection.NEUTRAL_REFRESH
            summary = f"{label}: {t_val:.2f} unchanged ({b_yr} -> {t_yr} vintage)"
        return SlotRiskDeltaRow(
            section_id=target.section_id,
            slot_id=target.slot_id,
            required_subject=target.required_subject,
            change_kind=kind,
            risk_direction=direction,
            base_verdict=base.verdict.value,
            target_verdict=target.verdict.value,
            metric_or_status_delta=summary,
            added_evidence_ids=added_evs,
            removed_evidence_ids=removed_evs,
            superseded_evidence_ids=sup_evs,
            base_claim=base.validated_fact_claim,
            target_claim=target.validated_fact_claim,
        )

    # 4. Domain-specific: Sanctions Designations & FinCEN Advisories / 311 Special Measures
    is_sanc = _is_sanctions_or_advisory_claim(base) or _is_sanctions_or_advisory_claim(target)
    if is_sanc and target.verdict != SlotVerdict.CONTESTED:
        if (
            base.verdict in (SlotVerdict.UNPUBLISHED_GAP, SlotVerdict.PROVEN_ABSENCE)
            and target.verdict == SlotVerdict.RESOLVED
        ):
            return SlotRiskDeltaRow(
                section_id=target.section_id,
                slot_id=target.slot_id,
                required_subject=target.required_subject,
                change_kind=SlotChangeKind.SANCTIONS_OR_ADVISORY_ADDED,
                risk_direction=RiskDirection.RISK_INCREASED,
                base_verdict=base.verdict.value,
                target_verdict=target.verdict.value,
                metric_or_status_delta=f"Sanctions/Advisory active ({base.verdict.value} -> RESOLVED)",
                added_evidence_ids=added_evs,
                removed_evidence_ids=removed_evs,
                superseded_evidence_ids=sup_evs,
                base_claim=base.validated_fact_claim,
                target_claim=target.validated_fact_claim,
            )
        if base.verdict == SlotVerdict.RESOLVED and target.verdict == SlotVerdict.PROVEN_ABSENCE:
            return SlotRiskDeltaRow(
                section_id=target.section_id,
                slot_id=target.slot_id,
                required_subject=target.required_subject,
                change_kind=SlotChangeKind.SANCTIONS_OR_ADVISORY_REMOVED,
                risk_direction=RiskDirection.RISK_DECREASED,
                base_verdict=base.verdict.value,
                target_verdict=target.verdict.value,
                metric_or_status_delta="Sanctions/Advisory cleared (RESOLVED -> PROVEN_ABSENCE)",
                added_evidence_ids=added_evs,
                removed_evidence_ids=removed_evs,
                superseded_evidence_ids=sup_evs,
                base_claim=base.validated_fact_claim,
                target_claim=target.validated_fact_claim,
            )
        if base.verdict == SlotVerdict.RESOLVED and target.verdict == SlotVerdict.RESOLVED:
            b_cnt_m = _DESIGNATION_COUNT_RE.search(base.validated_fact_claim)
            t_cnt_m = _DESIGNATION_COUNT_RE.search(target.validated_fact_claim)
            if b_cnt_m and t_cnt_m and int(b_cnt_m.group(1)) != int(t_cnt_m.group(1)):
                b_cnt = int(b_cnt_m.group(1))
                t_cnt = int(t_cnt_m.group(1))
                direction = (
                    RiskDirection.RISK_INCREASED if t_cnt > b_cnt else RiskDirection.RISK_DECREASED
                )
                summary = f"Designations: {b_cnt} -> {t_cnt} ({t_cnt - b_cnt:+d})"
            else:
                direction = RiskDirection.NEUTRAL_REFRESH
                summary = f"Sanctions/Advisory updated ({base.effective_as_of} -> {target.effective_as_of})"
            return SlotRiskDeltaRow(
                section_id=target.section_id,
                slot_id=target.slot_id,
                required_subject=target.required_subject,
                change_kind=SlotChangeKind.SANCTIONS_OR_ADVISORY_UPDATED,
                risk_direction=direction,
                base_verdict=base.verdict.value,
                target_verdict=target.verdict.value,
                metric_or_status_delta=summary,
                added_evidence_ids=added_evs,
                removed_evidence_ids=removed_evs,
                superseded_evidence_ids=sup_evs,
                base_claim=base.validated_fact_claim,
                target_claim=target.validated_fact_claim,
            )

    # 5. Verdict transitions (`CONTESTED`, `UNPUBLISHED_GAP`, `PROVEN_ABSENCE <-> RESOLVED`)
    if not same_verdict:
        if target.verdict == SlotVerdict.CONTESTED:
            kind = SlotChangeKind.NEW_CONTRADICTION
            direction = RiskDirection.RISK_INCREASED
            summary = f"New cross-authority contradiction ({base.verdict.value} -> CONTESTED)"
        elif base.verdict == SlotVerdict.CONTESTED and target.verdict in (
            SlotVerdict.RESOLVED,
            SlotVerdict.PROVEN_ABSENCE,
        ):
            kind = SlotChangeKind.CONTRADICTION_RESOLVED
            direction = RiskDirection.RISK_DECREASED
            summary = f"Contradiction resolved (CONTESTED -> {target.verdict.value})"
        elif base.verdict == SlotVerdict.UNPUBLISHED_GAP and target.verdict in (
            SlotVerdict.RESOLVED,
            SlotVerdict.PROVEN_ABSENCE,
        ):
            kind = SlotChangeKind.GAP_RESOLVED
            direction = RiskDirection.COVERAGE_EXPANDED
            summary = f"Gap resolved (UNPUBLISHED_GAP -> {target.verdict.value})"
        elif target.verdict == SlotVerdict.UNPUBLISHED_GAP:
            kind = SlotChangeKind.COVERAGE_REGRESSED
            direction = RiskDirection.COVERAGE_REGRESSED
            summary = f"Coverage regressed ({base.verdict.value} -> UNPUBLISHED_GAP)"
        else:
            kind = SlotChangeKind.VERDICT_TRANSITION
            direction = RiskDirection.NEUTRAL_REFRESH
            summary = f"Verdict transition ({base.verdict.value} -> {target.verdict.value})"
        return SlotRiskDeltaRow(
            section_id=target.section_id,
            slot_id=target.slot_id,
            required_subject=target.required_subject,
            change_kind=kind,
            risk_direction=direction,
            base_verdict=base.verdict.value,
            target_verdict=target.verdict.value,
            metric_or_status_delta=summary,
            added_evidence_ids=added_evs,
            removed_evidence_ids=removed_evs,
            superseded_evidence_ids=sup_evs,
            base_claim=base.validated_fact_claim,
            target_claim=target.validated_fact_claim,
        )

    # 6. Same verdict: `[WEB_DELTA_REQUIRED]` flag transition or claim / evidence refresh
    b_has_delta = "[WEB_DELTA_REQUIRED:" in base.validated_fact_claim
    t_has_delta = "[WEB_DELTA_REQUIRED:" in target.validated_fact_claim
    b_core = _WEB_DELTA_TAG_RE.sub("", base.validated_fact_claim).strip()
    t_core = _WEB_DELTA_TAG_RE.sub("", target.validated_fact_claim).strip()
    if b_has_delta != t_has_delta and b_core == t_core:
        direction = RiskDirection.RISK_INCREASED if t_has_delta else RiskDirection.RISK_DECREASED
        summary = (
            "Post-MER WEB_DELTA_REQUIRED flag triggered"
            if t_has_delta
            else "Post-MER WEB_DELTA_REQUIRED flag cleared"
        )
        return SlotRiskDeltaRow(
            section_id=target.section_id,
            slot_id=target.slot_id,
            required_subject=target.required_subject,
            change_kind=SlotChangeKind.WEB_DELTA_FLAG_CHANGED,
            risk_direction=direction,
            base_verdict=base.verdict.value,
            target_verdict=target.verdict.value,
            metric_or_status_delta=summary,
            added_evidence_ids=added_evs,
            removed_evidence_ids=removed_evs,
            superseded_evidence_ids=sup_evs,
            base_claim=base.validated_fact_claim,
            target_claim=target.validated_fact_claim,
        )

    if not same_claim:
        return SlotRiskDeltaRow(
            section_id=target.section_id,
            slot_id=target.slot_id,
            required_subject=target.required_subject,
            change_kind=SlotChangeKind.CLAIM_UPDATED,
            risk_direction=RiskDirection.NEUTRAL_REFRESH,
            base_verdict=base.verdict.value,
            target_verdict=target.verdict.value,
            metric_or_status_delta=f"Claim updated ({base.effective_as_of} -> {target.effective_as_of})",
            added_evidence_ids=added_evs,
            removed_evidence_ids=removed_evs,
            superseded_evidence_ids=sup_evs,
            base_claim=base.validated_fact_claim,
            target_claim=target.validated_fact_claim,
        )

    return SlotRiskDeltaRow(
        section_id=target.section_id,
        slot_id=target.slot_id,
        required_subject=target.required_subject,
        change_kind=SlotChangeKind.EVIDENCE_REFRESHED,
        risk_direction=RiskDirection.NEUTRAL_REFRESH,
        base_verdict=base.verdict.value,
        target_verdict=target.verdict.value,
        metric_or_status_delta=f"Evidence anchor refreshed ({base.effective_as_of} -> {target.effective_as_of})",
        added_evidence_ids=added_evs,
        removed_evidence_ids=removed_evs,
        superseded_evidence_ids=sup_evs,
        base_claim=base.validated_fact_claim,
        target_claim=target.validated_fact_claim,
    )


def diff_audit_bundles(
    base_bundle: AuditBundleSnapshot,
    target_bundle: AuditBundleSnapshot,
) -> DossierDiffDeliverable:
    """
    Compute deterministic run-to-run `DossierDiffDeliverable` between `base_bundle` (`run_a`)
    and `target_bundle` (`run_b`).
    """
    superseded_by_map: dict[str, str] = {}
    for edge in target_bundle.master_provenance_edges:
        if edge.relation == ProvenanceRelation.SUPERSEDES:
            superseded_by_map[edge.to_evidence_id] = edge.from_evidence_id

    for clm in target_bundle.atomic_claims:
        cited, inline_sup = parse_evidence_ids_display(clm.evidence_ids_display)
        if cited and inline_sup:
            for old_id in inline_sup:
                superseded_by_map.setdefault(old_id, cited[0])

    base_claims_map = {(c.section_id, c.slot_id): c for c in base_bundle.atomic_claims}
    target_claims_map = {(c.section_id, c.slot_id): c for c in target_bundle.atomic_claims}

    sec_titles: dict[str, str] = {}
    sec_order: list[str] = []
    for rr in (*target_bundle.rollup_rows, *base_bundle.rollup_rows):
        if rr.section_id not in sec_titles:
            sec_titles[rr.section_id] = rr.section_title
        if rr.section_id not in sec_order:
            sec_order.append(rr.section_id)

    all_keys = set(base_claims_map) | set(target_claims_map)
    for sec_id, _ in sorted(all_keys):
        if sec_id not in sec_order:
            sec_order.append(sec_id)
        if sec_id not in sec_titles:
            sec_titles[sec_id] = sec_id.replace("_", " ").title()

    sec_index_rank = {sid: idx for idx, sid in enumerate(sec_order)}
    ordered_keys = sorted(all_keys, key=lambda k: (sec_index_rank.get(k[0], 999), k[0], k[1]))

    slot_deltas: list[SlotRiskDeltaRow] = []
    unchanged_count = 0

    per_sec_counts: dict[str, dict[str, int]] = {
        sid: {
            "compared": 0,
            "changed": 0,
            "unchanged": 0,
            RiskDirection.RISK_INCREASED.value: 0,
            RiskDirection.RISK_DECREASED.value: 0,
            RiskDirection.COVERAGE_EXPANDED.value: 0,
            RiskDirection.COVERAGE_REGRESSED.value: 0,
            RiskDirection.NEUTRAL_REFRESH.value: 0,
        }
        for sid in sec_order
    }

    for key in ordered_keys:
        sec_id = key[0]
        stats = per_sec_counts[sec_id]
        stats["compared"] += 1
        delta = _classify_pair_delta(
            base_claims_map.get(key),
            target_claims_map.get(key),
            superseded_by_map,
        )
        if delta is None:
            unchanged_count += 1
            stats["unchanged"] += 1
        else:
            slot_deltas.append(delta)
            stats["changed"] += 1
            stats[delta.risk_direction.value] += 1

    section_summaries = tuple(
        SectionDeltaSummaryRow(
            section_id=sid,
            section_title=sec_titles[sid],
            compared_slots=per_sec_counts[sid]["compared"],
            changed_slots=per_sec_counts[sid]["changed"],
            unchanged_slots=per_sec_counts[sid]["unchanged"],
            risk_increased_count=per_sec_counts[sid][RiskDirection.RISK_INCREASED.value],
            risk_decreased_count=per_sec_counts[sid][RiskDirection.RISK_DECREASED.value],
            coverage_expanded_count=per_sec_counts[sid][RiskDirection.COVERAGE_EXPANDED.value],
            coverage_regressed_count=per_sec_counts[sid][RiskDirection.COVERAGE_REGRESSED.value],
            neutral_refresh_count=per_sec_counts[sid][RiskDirection.NEUTRAL_REFRESH.value],
        )
        for sid in sec_order
        if per_sec_counts[sid]["compared"] > 0
    )

    base_ev_map = {e.evidence_id: e for e in base_bundle.master_evidence_rows}
    target_ev_map = {e.evidence_id: e for e in target_bundle.master_evidence_rows}

    ev_deltas: list[EvidenceAnchorDeltaRow] = []
    for ev_id in sorted(target_ev_map.keys() - base_ev_map.keys()):
        ev = target_ev_map[ev_id]
        ev_deltas.append(
            EvidenceAnchorDeltaRow(
                delta_status="ADDED",
                evidence_id=ev_id,
                replaced_by_evidence_id=None,
                source_and_tier=ev.source_and_tier,
                doc_date=ev.doc_date,
                location_anchor=ev.location_anchor,
            )
        )

    for ev_id in sorted(base_ev_map.keys() - target_ev_map.keys()):
        ev = base_ev_map[ev_id]
        rep_id = superseded_by_map.get(ev_id)
        status = "SUPERSEDED" if rep_id else "REMOVED"
        ev_deltas.append(
            EvidenceAnchorDeltaRow(
                delta_status=status,
                evidence_id=ev_id,
                replaced_by_evidence_id=rep_id,
                source_and_tier=ev.source_and_tier,
                doc_date=ev.doc_date,
                location_anchor=ev.location_anchor,
            )
        )

    identical_sha = hmac.compare_digest(
        base_bundle.run_record.deliverable_sha256,
        target_bundle.run_record.deliverable_sha256,
    )
    jur_lbl = target_bundle.run_record.jurisdiction_label
    if base_bundle.run_record.jurisdiction_label != jur_lbl:
        jur_lbl = f"{base_bundle.run_record.jurisdiction_label} vs {jur_lbl}"

    return DossierDiffDeliverable(
        jurisdiction_label=jur_lbl,
        base_run=base_bundle.run_record,
        target_run=target_bundle.run_record,
        identical_deliverable_sha256=identical_sha,
        total_compared_slots=len(ordered_keys),
        unchanged_slot_count=unchanged_count,
        section_summaries=section_summaries,
        slot_deltas=tuple(slot_deltas),
        evidence_deltas=tuple(ev_deltas),
    )


def diff_audit_spine_runs(
    store: AuditSpineStore,
    base_run_id: str,
    target_run_id: str,
    *,
    specs_by_id: Mapping[str, SubjectMapSpec] | None = None,
) -> DossierDiffDeliverable:
    """Compare two explicit `run_id` records stored in `AuditSpineStore`."""
    base_bundle = build_audit_bundle_from_spine(store, base_run_id, specs_by_id=specs_by_id)
    target_bundle = build_audit_bundle_from_spine(store, target_run_id, specs_by_id=specs_by_id)
    return diff_audit_bundles(base_bundle, target_bundle)


def diff_latest_jurisdiction_runs(
    store: AuditSpineStore,
    jurisdiction_query: str,
    *,
    specs_by_id: Mapping[str, SubjectMapSpec] | None = None,
) -> DossierDiffDeliverable:
    """Compare the two most recent persisted `AuditSpineStore` runs for `jurisdiction_query`."""
    runs = store.list_runs_for_jurisdiction(jurisdiction_query, limit=2)
    if len(runs) < 2:
        raise ValueError(
            f"At least 2 persisted AuditSpineStore runs are required for {jurisdiction_query!r} "
            f"(found {len(runs)})."
        )
    target_rec, base_rec = runs[0], runs[1]
    return diff_audit_spine_runs(
        store,
        base_rec.run_id,
        target_rec.run_id,
        specs_by_id=specs_by_id,
    )
