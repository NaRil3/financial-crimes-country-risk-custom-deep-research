"""
Subject Map Deliverable Compiler (`UD-001`, `UD-002`, `UD-004`, `UD-013`, Milestone M5).

Executes a `SubjectMapSpec` DAG in topological order:
  1. Resolves `deterministic_fatf_truth` and `deterministic_index_vault` slots directly from
     `CountryPreflightDossier` / `FatfVaultClient` / `IndicesVaultStore` (`ZERO_LLM`).
  2. Evaluates `validated_claim` candidates through `FourGateValidator`, logging rejected
     candidates into `RejectionAuditRow` and resolving exhausted slots to `UNPUBLISHED_GAP`.
  3. Compiles interlocked Markdown tables (`Table A: Section Resolution Matrix`,
     `Table B: Evidence Audit Ledger`, and `Table C: Rejection & Supersession Log`).
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Mapping, Sequence

from fincrime_research.models import (
    AuthorityTier,
    JurisdictionLens,
    ProvenanceEdge,
    ProvenanceRelation,
    SlotVerdict,
)
from fincrime_research.specs.subject_map import (
    ResolutionMechanism,
    SubjectMapSpec,
    SubjectSlotSpec,
)
from fincrime_research.validation.gates import (
    CandidateClaim,
    FourGateValidator,
    ValidationFailureCode,
)
from fincrime_research.vault import (
    CountryPreflightDossier,
    FatfVaultClient,
    IndicesVaultStore,
)


_AFFIRMATIVE_REGIME_STATUS_RE = re.compile(
    r"\b(?:publicly\s+accessible|open\s+to\s+the\s+general\s+public|licensed\s+and\s+permitted|"
    r"fully\s+operational|enacted\s+and\s+in\s+force|freely\s+accessible|mandatory\s+public\s+register)\b",
    re.IGNORECASE,
)
_OPPOSING_RESTRICTION_STATUS_RE = re.compile(
    r"\b(?:restricted\s+to\s+competent\s+authorities|suspended|repealed|unconstitutional|"
    r"prohibited|banned|not\s+operational|not\s+publicly\s+accessible|"
    r"not\s+accessible\s+to\s+the\s+general\s+public|closed\s+to\s+the\s+public)\b",
    re.IGNORECASE,
)


def are_claims_contradictory(
    claim_a: CandidateClaim,
    claim_b: CandidateClaim,
) -> tuple[bool, str]:
    """
    Determine whether two passing authoritative claims on the same slot genuinely contradict
    each other (`CONTESTED` / `contradicts`) vs. independently corroborate (`supports`).
    """
    pol_a = claim_a.claim_polarity.strip().upper()
    pol_b = claim_b.claim_polarity.strip().upper()
    if pol_a != pol_b:
        return (
            True,
            f"Polarity conflict ({claim_a.evidence_id}={pol_a} vs {claim_b.evidence_id}={pol_b})",
        )

    txt_a = f"{claim_a.fact_claim} {claim_a.verbatim_span}"
    txt_b = f"{claim_b.fact_claim} {claim_b.verbatim_span}"
    a_aff = bool(_AFFIRMATIVE_REGIME_STATUS_RE.search(txt_a))
    b_aff = bool(_AFFIRMATIVE_REGIME_STATUS_RE.search(txt_b))
    a_opp = bool(_OPPOSING_RESTRICTION_STATUS_RE.search(txt_a))
    b_opp = bool(_OPPOSING_RESTRICTION_STATUS_RE.search(txt_b))
    if (a_aff and b_opp and not a_opp) or (b_aff and a_opp and not b_opp):
        return (
            True,
            f"Opposing statutory/operational status markers between {claim_a.evidence_id} and {claim_b.evidence_id}",
        )

    return (False, "Independent authoritative corroboration")


@dataclass(frozen=True)
class SectionMatrixRow:
    slot_id: str
    required_subject: str
    validated_fact_claim: str
    effective_as_of: str
    tier_and_lens: str
    verdict: SlotVerdict
    evidence_ids_display: str


@dataclass(frozen=True)
class EvidenceLedgerRow:
    evidence_id: str
    source_and_tier: str
    doc_date: str
    location_anchor: str
    verbatim_span: str
    gate_verdicts: str


@dataclass(frozen=True)
class RejectionAuditRow:
    slot_id: str
    evidence_id: str
    failure_code: ValidationFailureCode
    detail: str


@dataclass(frozen=True)
class ResolvedSectionDeliverable:
    jurisdiction_label: str
    section_spec: SubjectMapSpec
    matrix_rows: tuple[SectionMatrixRow, ...]
    evidence_rows: tuple[EvidenceLedgerRow, ...]
    rejection_rows: tuple[RejectionAuditRow, ...]
    provenance_edges: tuple[ProvenanceEdge, ...] = ()

    def to_markdown(self) -> str:
        """Render interlocked prose-free Markdown tables (`UD-002`)."""
        lines = [
            f"# {self.section_spec.title} — `{self.jurisdiction_label}`",
            "",
            "## Table A: Section Resolution Matrix",
            "| Slot ID | Required Subject | Validated Fact Claim | Effective / As-Of | Tier & Lens | Verdict | Evidence IDs |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for r in self.matrix_rows:
            claim_esc = r.validated_fact_claim.replace("|", "\\|")
            subj_esc = r.required_subject.replace("|", "\\|")
            lines.append(
                f"| `{r.slot_id}` | {subj_esc} | {claim_esc} | `{r.effective_as_of}` | "
                f"`{r.tier_and_lens}` | `{r.verdict.value}` | {r.evidence_ids_display} |"
            )

        lines.extend(
            [
                "",
                "## Table B: Evidence Audit Ledger",
                "| Evidence ID | Source & Tier | Doc Date | Location Anchor | Verbatim Span | Gate Verdicts |",
                "| :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for ev in self.evidence_rows:
            span_esc = " ".join(ev.verbatim_span.split()).replace("|", "\\|")
            src_esc = ev.source_and_tier.replace("|", "\\|")
            anc_esc = ev.location_anchor.replace("|", "\\|")
            lines.append(
                f"| `{ev.evidence_id}` | {src_esc} | `{ev.doc_date}` | `{anc_esc}` | "
                f"*{span_esc}* | `{ev.gate_verdicts}` |"
            )

        if self.rejection_rows:
            lines.extend(
                [
                    "",
                    "## Table C: Rejected / Superseded Candidate Audit Log",
                    "| Slot ID | Candidate Evidence ID | Failure Code | Audit Detail |",
                    "| :--- | :--- | :--- | :--- |",
                ]
            )
            for rej in self.rejection_rows:
                det_esc = rej.detail.replace("|", "\\|")
                lines.append(
                    f"| `{rej.slot_id}` | `{rej.evidence_id}` | `{rej.failure_code.value}` | {det_esc} |"
                )

        if self.provenance_edges:
            lines.extend(
                [
                    "",
                    "## Table D: Provenance & Contradiction Graph",
                    "| Slot ID | From Evidence ID | Relation | To Evidence ID | Audit Detail |",
                    "| :--- | :--- | :--- | :--- | :--- |",
                ]
            )
            for edge in self.provenance_edges:
                ed_esc = edge.detail.replace("|", "\\|")
                lines.append(
                    f"| `{edge.slot_id}` | `{edge.from_evidence_id}` | `{edge.relation.value}` | "
                    f"`{edge.to_evidence_id}` | {ed_esc} |"
                )

        return "\n".join(lines) + "\n"


def _format_tier_lens(tier: AuthorityTier | None, lens: JurisdictionLens | None) -> str:
    t_str = f"T{int(tier)}" if tier is not None else "N/A"
    l_str = lens.value.replace("_MULTILATERAL", "").replace("_PRIMARY", "") if lens else "N/A"
    return f"{t_str} · {l_str}"


class SectionDeliverableCompiler:
    """Compiles a `SubjectMapSpec` into validated, interlocked Markdown tables."""

    def __init__(
        self,
        validator: FourGateValidator,
        fatf_vault: FatfVaultClient | None = None,
        indices_vault: IndicesVaultStore | None = None,
    ) -> None:
        self.validator = validator
        self.fatf_vault = fatf_vault
        self.indices_vault = indices_vault

    def _resolve_fatf_truth_slot(
        self,
        slot: SubjectSlotSpec,
        dossier: CountryPreflightDossier,
        evidence_out: dict[str, EvidenceLedgerRow],
        provenance_out: list[ProvenanceEdge],
    ) -> SectionMatrixRow:
        if slot.fatf_metric is None:
            raise ValueError(f"Slot {slot.slot_id!r} missing required fatf_metric.")
        if self.fatf_vault is None or dossier.iso3 is None:
            return SectionMatrixRow(
                slot_id=slot.slot_id,
                required_subject=slot.description,
                validated_fact_claim="No Tier-0 FATF vault configured for deterministic rating lookup.",
                effective_as_of="N/A",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.UNPUBLISHED_GAP,
                evidence_ids_display="—",
            )

        pkt = self.fatf_vault.fetch_stitched_evidence_packet(
            dossier.iso3, slot.fatf_metric, max_primary_chunks=1
        )
        if pkt.truth is None:
            return SectionMatrixRow(
                slot_id=slot.slot_id,
                required_subject=slot.description,
                validated_fact_claim=f"No published {slot.fatf_metric} rating found in FATF Consolidated Ratings.",
                effective_as_of="N/A",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.UNPUBLISHED_GAP,
                evidence_ids_display="—",
            )

        t = pkt.truth
        traj_str = " -> ".join(
            f"{s.rating} ({s.report_type} {s.report_date[:7]})" for s in pkt.trajectory
        )
        delta_note = (
            f" [WEB_DELTA_REQUIRED: sync_status={t.sync_status} post-{t.last_updated_date}]"
            if (slot.fatf_metric in dossier.metrics_requiring_web_delta or t.sync_status != "IN_SYNC")
            else ""
        )
        claim = (
            f"Rated {t.current_rating} on {t.metric_id} under {t.methodology_year} Methodology "
            f"({t.assessing_body}, {t.last_updated_report_type} {t.last_updated_date})"
            + (f"; trajectory: {traj_str}." if traj_str else ".")
            + delta_note
        )

        # Prefer conclusion chunk as primary citation anchor if available
        conc_chunks = [c for c in pkt.chunks if c.is_conclusion_anchor]
        anchor_chunks = conc_chunks or list(pkt.chunks[:1])

        ev_displays: list[str] = []
        for ch in anchor_chunks:
            if ch.superseded_lineage_ids:
                sup = ", ".join(f"`EV-FATF-{s}`" for s in ch.superseded_lineage_ids[:2])
                ev_displays.append(f"`{ch.evidence_id}` *(supersedes {sup})*")
                for sup_raw in ch.superseded_lineage_ids[:2]:
                    provenance_out.append(
                        ProvenanceEdge(
                            slot_id=slot.slot_id,
                            from_evidence_id=ch.evidence_id,
                            relation=ProvenanceRelation.SUPERSEDES,
                            to_evidence_id=f"EV-FATF-{sup_raw}",
                            detail=f"{ch.report_type} ({ch.publication_date}) supersedes prior evaluation chunk",
                        )
                    )
            else:
                ev_displays.append(f"`{ch.evidence_id}`")

            evidence_out[ch.evidence_id] = EvidenceLedgerRow(
                evidence_id=ch.evidence_id,
                source_and_tier=f"{ch.assessing_body} {ch.report_type} (`fatf_rag.db`) · T1",
                doc_date=ch.publication_date,
                location_anchor=f"{ch.micro_header} (p. {ch.page_start}–{ch.page_end})",
                verbatim_span=ch.raw_body[:260],
                gate_verdicts="A:T1 · B:VERBATIM · C:ACTIVE · D:ZERO_LLM_TRUTH",
            )

        if not ev_displays:
            truth_ev_id = f"EV-FATF-TRUTH-{t.jurisdiction_iso3}-{t.methodology_year}-{t.metric_id}"
            ev_displays.append(f"`{truth_ev_id}`")
            evidence_out[truth_ev_id] = EvidenceLedgerRow(
                evidence_id=truth_ev_id,
                source_and_tier=f"FATF Consolidated Ratings ({t.assessing_body}) · T1",
                doc_date=t.last_updated_date,
                location_anchor=f"ratings_truth :: {t.jurisdiction_iso3} {t.metric_id}",
                verbatim_span=f"{t.metric_id}: {t.current_rating} ({t.last_updated_report_type}, {t.last_updated_date})",
                gate_verdicts="A:T1 · B:VERBATIM · C:ACTIVE · D:ZERO_LLM_TRUTH",
            )

        return SectionMatrixRow(
            slot_id=slot.slot_id,
            required_subject=slot.description,
            validated_fact_claim=claim,
            effective_as_of=t.last_updated_date,
            tier_and_lens="T1 · GLOBAL",
            verdict=SlotVerdict.RESOLVED,
            evidence_ids_display=", ".join(ev_displays),
        )

    def _resolve_index_vault_slot(
        self,
        slot: SubjectSlotSpec,
        dossier: CountryPreflightDossier,
        min_pub_date: str | None,
        evidence_out: dict[str, EvidenceLedgerRow],
        provenance_out: list[ProvenanceEdge],
    ) -> SectionMatrixRow:
        if slot.index_id is None or slot.indicator_id is None:
            raise ValueError(f"Slot {slot.slot_id!r} missing required index_id/indicator_id.")
        min_yr = int(min_pub_date[:4]) if min_pub_date and min_pub_date[:4].isdigit() else None

        matches = [
            o
            for o in dossier.active_index_observations
            if o.index_id == slot.index_id
            and o.indicator_id == slot.indicator_id
            and (min_yr is None or o.vintage_year >= min_yr)
        ]
        if not matches and self.indices_vault is not None:
            matches = self.indices_vault.query_active_observations(
                dossier.parent_iso2,
                index_ids=[slot.index_id],
                indicator_ids=[slot.indicator_id],
                min_year=min_yr,
            )

        if not matches:
            return SectionMatrixRow(
                slot_id=slot.slot_id,
                required_subject=slot.description,
                validated_fact_claim=(
                    f"No {slot.index_id} '{slot.indicator_id}' score meeting cutoff in Indices Vault."
                ),
                effective_as_of="N/A",
                tier_and_lens="T2 · NGO_CIVIL_SOCIETY",
                verdict=SlotVerdict.UNPUBLISHED_GAP,
                evidence_ids_display="—",
            )

        obs = matches[0]
        traj_str = ""
        if self.indices_vault is not None:
            traj = self.indices_vault.get_indicator_trajectory(
                dossier.parent_iso2, obs.index_id, obs.indicator_id
            )
            if len(traj) > 1:
                traj_str = "; trajectory: " + " -> ".join(
                    f"{x.numeric_value:.2f} ({x.vintage_year})" for x in traj
                )

        claim = (
            f"{obs.indicator_label} score: {obs.numeric_value:.2f} / {obs.scale_max:g} "
            f"({obs.vintage_year} vintage, {obs.polarity.value}){traj_str}."
        )
        if obs.supersedes_observation_id:
            ev_disp = f"`{obs.evidence_id}` *(supersedes `EV-IDX-{obs.supersedes_observation_id}`)*"
            provenance_out.append(
                ProvenanceEdge(
                    slot_id=slot.slot_id,
                    from_evidence_id=obs.evidence_id,
                    relation=ProvenanceRelation.SUPERSEDES,
                    to_evidence_id=f"EV-IDX-{obs.supersedes_observation_id}",
                    detail=f"{obs.index_id} {obs.vintage_year} vintage supersedes prior vintage score",
                )
            )
        else:
            ev_disp = f"`{obs.evidence_id}`"
        evidence_out[obs.evidence_id] = EvidenceLedgerRow(
            evidence_id=obs.evidence_id,
            source_and_tier=f"{obs.index_id} (`indices_vault.db`) · T2",
            doc_date=str(obs.vintage_year),
            location_anchor=obs.cell_anchor,
            verbatim_span=f"{obs.country_label_raw} | {obs.indicator_label}: {obs.numeric_value:.2f}",
            gate_verdicts="A:T2 · B:CELL_ANCHOR · C:ACTIVE · D:ZERO_LLM_TRUTH",
        )
        return SectionMatrixRow(
            slot_id=slot.slot_id,
            required_subject=slot.description,
            validated_fact_claim=claim,
            effective_as_of=str(obs.vintage_year),
            tier_and_lens="T2 · NGO_CIVIL_SOCIETY",
            verdict=SlotVerdict.RESOLVED,
            evidence_ids_display=ev_disp,
        )

    def compile_section(
        self,
        spec: SubjectMapSpec,
        dossier: CountryPreflightDossier,
        candidates_by_slot: Mapping[str, Sequence[CandidateClaim]] | None = None,
        min_pub_date: str | None = None,
    ) -> ResolvedSectionDeliverable:
        """Execute `spec` in topological order and compile interlocked Markdown tables."""
        cand_map = candidates_by_slot or {}
        matrix_rows: list[SectionMatrixRow] = []
        evidence_out: dict[str, EvidenceLedgerRow] = {}
        rejections: list[RejectionAuditRow] = []
        provenance_out: list[ProvenanceEdge] = []
        verdict_by_slot: dict[str, SlotVerdict] = {}

        for slot in spec.topological_slots():
            if slot.depends_on is not None:
                parent_verdict = verdict_by_slot.get(slot.depends_on)
                if parent_verdict not in slot.activate_on_verdicts:
                    continue  # Conditional child branch inactive

            if slot.resolution == ResolutionMechanism.DETERMINISTIC_FATF_TRUTH:
                row = self._resolve_fatf_truth_slot(slot, dossier, evidence_out, provenance_out)
                verdict_by_slot[slot.slot_id] = row.verdict
                matrix_rows.append(row)
                continue

            if slot.resolution == ResolutionMechanism.DETERMINISTIC_INDEX_VAULT:
                row = self._resolve_index_vault_slot(
                    slot, dossier, min_pub_date, evidence_out, provenance_out
                )
                verdict_by_slot[slot.slot_id] = row.verdict
                matrix_rows.append(row)
                continue

            # `validated_claim`: evaluate candidates through the 4-Gate Validator
            slot_candidates = cand_map.get(slot.slot_id, ())
            passing: list[tuple[CandidateClaim, str, str]] = []

            for cand in slot_candidates:
                res = self.validator.validate(
                    slot=slot,
                    candidate=cand,
                    jurisdiction_iso=dossier.canonical_iso2,
                    min_pub_date=min_pub_date,
                    must_not_cover=spec.must_not_cover,
                )
                if res.passed:
                    tl = _format_tier_lens(res.resolved_tier, res.resolved_lens)
                    badges = " · ".join(res.gate_badges)
                    passing.append((cand, tl, badges))
                elif res.failure_code is not None:
                    rejections.append(
                        RejectionAuditRow(
                            slot_id=slot.slot_id,
                            evidence_id=cand.evidence_id,
                            failure_code=res.failure_code,
                            detail=res.failure_detail or res.failure_code.value,
                        )
                    )

            if not passing:
                verdict_by_slot[slot.slot_id] = SlotVerdict.UNPUBLISHED_GAP
                matrix_rows.append(
                    SectionMatrixRow(
                        slot_id=slot.slot_id,
                        required_subject=slot.description,
                        validated_fact_claim="No candidate claim passed all 4 validation gates across vetted leads.",
                        effective_as_of="N/A",
                        tier_and_lens=f"T{int(slot.minimum_tier)}+ REQUIRED",
                        verdict=SlotVerdict.UNPUBLISHED_GAP,
                        evidence_ids_display="—",
                    )
                )
                continue

            # Deduplicate identical evidence_ids while preserving order
            unique_passing: list[tuple[CandidateClaim, str, str]] = []
            seen_ev_ids: set[str] = set()
            for item in passing:
                if item[0].evidence_id not in seen_ev_ids:
                    seen_ev_ids.add(item[0].evidence_id)
                    unique_passing.append(item)
            passing = unique_passing

            primary_cand, primary_tl, _ = passing[0]
            has_contradiction = False

            for sec_cand, _, _ in passing[1:]:
                is_contra, reason = are_claims_contradictory(primary_cand, sec_cand)
                if is_contra:
                    has_contradiction = True
                    provenance_out.append(
                        ProvenanceEdge(
                            slot_id=slot.slot_id,
                            from_evidence_id=sec_cand.evidence_id,
                            relation=ProvenanceRelation.CONTRADICTS,
                            to_evidence_id=primary_cand.evidence_id,
                            detail=reason,
                        )
                    )
                else:
                    provenance_out.append(
                        ProvenanceEdge(
                            slot_id=slot.slot_id,
                            from_evidence_id=sec_cand.evidence_id,
                            relation=ProvenanceRelation.SUPPORTS,
                            to_evidence_id=primary_cand.evidence_id,
                            detail=reason,
                        )
                    )

            if has_contradiction:
                verdict = SlotVerdict.CONTESTED
                merged_claim = " | VS | ".join(
                    f"[{c.evidence_id}] {c.fact_claim.strip()}" for c, _, _ in passing
                )
            elif primary_cand.claim_polarity.upper() == "PROVEN_ABSENCE":
                verdict = SlotVerdict.PROVEN_ABSENCE
                merged_claim = primary_cand.fact_claim
            else:
                verdict = SlotVerdict.RESOLVED
                merged_claim = primary_cand.fact_claim

            for cand, tl, badges in passing:
                evidence_out[cand.evidence_id] = EvidenceLedgerRow(
                    evidence_id=cand.evidence_id,
                    source_and_tier=f"{cand.source_label} · {tl.split(' · ')[0]}",
                    doc_date=cand.doc_date or "N/A",
                    location_anchor=cand.location_anchor,
                    verbatim_span=cand.verbatim_span,
                    gate_verdicts=badges,
                )

            verdict_by_slot[slot.slot_id] = verdict
            matrix_rows.append(
                SectionMatrixRow(
                    slot_id=slot.slot_id,
                    required_subject=slot.description,
                    validated_fact_claim=merged_claim,
                    effective_as_of=primary_cand.effective_as_of,
                    tier_and_lens=primary_tl,
                    verdict=verdict,
                    evidence_ids_display=", ".join(f"`{c.evidence_id}`" for c, _, _ in passing),
                )
            )

        jur_label = f"{dossier.jurisdiction_name or dossier.requested_code} ({dossier.canonical_iso2})"
        return ResolvedSectionDeliverable(
            jurisdiction_label=jur_label,
            section_spec=spec,
            matrix_rows=tuple(matrix_rows),
            evidence_rows=tuple(evidence_out.values()),
            rejection_rows=tuple(rejections),
            provenance_edges=tuple(provenance_out),
        )
