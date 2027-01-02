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
    InferenceNode,
    JurisdictionLens,
    ProvenanceEdge,
    ProvenanceRelation,
    SlotVerdict,
)
from fincrime_research.specs.subject_map import (
    ResolutionMechanism,
    SectionTaxonomyCategory,
    SubjectMapSpec,
    SubjectSlotSpec,
)
from fincrime_research.validation.gates import (
    CandidateClaim,
    FourGateValidator,
    ValidationFailureCode,
    normalize_whitespace,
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


def _merge_evidence_ledger_row(
    existing: EvidenceLedgerRow | None,
    incoming: EvidenceLedgerRow,
) -> EvidenceLedgerRow:
    """
    Preserve all distinct verbatim source spans cited under the same `evidence_id` across
    multiple slots or sections so `Table B` / `Master Table B` retains 100% numeric and
    textual grounding for every citing claim.
    """
    if existing is None:
        return incoming
    ex_norm = normalize_whitespace(existing.verbatim_span)
    in_norm = normalize_whitespace(incoming.verbatim_span)
    if not in_norm or in_norm in ex_norm:
        return existing
    if ex_norm in in_norm:
        merged_span = incoming.verbatim_span
    else:
        merged_span = f"{existing.verbatim_span} [...] {incoming.verbatim_span}"
    return EvidenceLedgerRow(
        evidence_id=existing.evidence_id,
        source_and_tier=existing.source_and_tier,
        doc_date=existing.doc_date,
        location_anchor=existing.location_anchor,
        verbatim_span=merged_span,
        gate_verdicts=existing.gate_verdicts,
    )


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
    inference_nodes: tuple[InferenceNode, ...] = ()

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


@dataclass(frozen=True)
class SectionRollupRow:
    """Per-section executive summary row inside a multi-section Country Risk Dossier (`UD-026`, M12)."""

    section_index: int
    section_id: str
    section_title: str
    taxonomy_badge: str
    active_slots: int
    resolved_count: int
    proven_absence_count: int
    contested_count: int
    unpublished_gap_count: int
    web_delta_flag_count: int
    unique_evidence_count: int


@dataclass(frozen=True)
class DossierRejectionAuditRow:
    """Section-qualified rejection audit row inside Master Table C (`UD-026`, M12)."""

    section_id: str
    slot_id: str
    evidence_id: str
    failure_code: ValidationFailureCode
    detail: str


@dataclass(frozen=True)
class DossierProvenanceEdge:
    """Deduplicated cross-section provenance/contradiction edge inside Master Table D (`UD-026`, M12)."""

    slot_refs: tuple[str, ...]
    from_evidence_id: str
    relation: ProvenanceRelation
    to_evidence_id: str
    detail: str


@dataclass(frozen=True)
class ResolvedCountryDossierDeliverable:
    """
    Unified multi-section Country Risk Dossier Deliverable (`UD-001`, `UD-002`, `UD-026`, M12).

    Combines an executive cross-section Country Risk Rollup Matrix (`Table 0`) and per-section
    `Table A.1..A.N` matrices with a dossier-wide deduplicated `Master Table B: Evidence Audit Ledger`,
    `Master Table C: Rejected / Superseded Candidate Audit Log`, and
    `Master Table D: Provenance & Contradiction Graph`.
    """

    jurisdiction_label: str
    dossier_title: str
    min_pub_date: str | None
    section_deliverables: tuple[ResolvedSectionDeliverable, ...]
    rollup_rows: tuple[SectionRollupRow, ...]
    raw_evidence_row_count: int
    master_evidence_rows: tuple[EvidenceLedgerRow, ...]
    master_rejection_rows: tuple[DossierRejectionAuditRow, ...] = ()
    master_provenance_edges: tuple[DossierProvenanceEdge, ...] = ()
    master_inference_nodes: tuple[InferenceNode, ...] = ()

    def to_markdown(self) -> str:
        """Render unified prose-free multi-section Markdown dossier (`UD-001`, `UD-002`, `UD-026`)."""
        cutoff_lbl = self.min_pub_date or "NONE"
        n_secs = len(self.section_deliverables)
        n_unique_ev = len(self.master_evidence_rows)
        lines = [
            f"# {self.dossier_title} — `{self.jurisdiction_label}`",
            "",
            (
                f"*Cutoff: `{cutoff_lbl}` · Sections: `{n_secs}` · "
                f"Unique Evidence Anchors: `{n_unique_ev}` "
                f"(deduplicated from `{self.raw_evidence_row_count}` section citations)*"
            ),
            "",
            "## Table 0: Executive Country Risk Rollup Matrix",
            (
                "| # | Section ID | Section Title | Taxonomy | Active Slots | "
                "RESOLVED | PROVEN_ABSENCE | CONTESTED | UNPUBLISHED_GAP | WEB_DELTA | Section EVs |"
            ),
            "| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]

        tot_slots = 0
        tot_resolved = 0
        tot_absence = 0
        tot_contested = 0
        tot_gaps = 0
        tot_deltas = 0

        for rr in self.rollup_rows:
            tot_slots += rr.active_slots
            tot_resolved += rr.resolved_count
            tot_absence += rr.proven_absence_count
            tot_contested += rr.contested_count
            tot_gaps += rr.unpublished_gap_count
            tot_deltas += rr.web_delta_flag_count
            title_esc = rr.section_title.replace("|", "\\|")
            tax_esc = rr.taxonomy_badge.replace("|", "\\|")
            lines.append(
                f"| `A.{rr.section_index}` | `{rr.section_id}` | {title_esc} | `{tax_esc}` | "
                f"`{rr.active_slots}` | `{rr.resolved_count}` | `{rr.proven_absence_count}` | "
                f"`{rr.contested_count}` | `{rr.unpublished_gap_count}` | `{rr.web_delta_flag_count}` | "
                f"`{rr.unique_evidence_count}` |"
            )

        lines.append(
            f"| **ALL** | **`DOSSIER_TOTAL`** | **Unified Dossier Totals** | **`{n_secs} SECTIONS`** | "
            f"**`{tot_slots}`** | **`{tot_resolved}`** | **`{tot_absence}`** | **`{tot_contested}`** | "
            f"**`{tot_gaps}`** | **`{tot_deltas}`** | **`{n_unique_ev}` unique** (`{self.raw_evidence_row_count}` cited) |"
        )

        lines.extend(
            [
                "",
                f"## Section Resolution Matrices (Table A.1 – Table A.{n_secs})",
            ]
        )

        for idx, sec in enumerate(self.section_deliverables, start=1):
            lines.extend(
                [
                    "",
                    f"### Table A.{idx}: {sec.section_spec.title} (`{sec.section_spec.section_id}`)",
                    "| Slot ID | Required Subject | Validated Fact Claim | Effective / As-Of | Tier & Lens | Verdict | Evidence IDs |",
                    "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
                ]
            )
            for r in sec.matrix_rows:
                claim_esc = r.validated_fact_claim.replace("|", "\\|")
                subj_esc = r.required_subject.replace("|", "\\|")
                lines.append(
                    f"| `{r.slot_id}` | {subj_esc} | {claim_esc} | `{r.effective_as_of}` | "
                    f"`{r.tier_and_lens}` | `{r.verdict.value}` | {r.evidence_ids_display} |"
                )

        lines.extend(
            [
                "",
                "## Master Table B: Deduplicated Evidence Audit Ledger",
                "| Evidence ID | Source & Tier | Doc Date | Location Anchor | Verbatim Span | Gate Verdicts |",
                "| :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for ev in self.master_evidence_rows:
            span_esc = " ".join(ev.verbatim_span.split()).replace("|", "\\|")
            src_esc = ev.source_and_tier.replace("|", "\\|")
            anc_esc = ev.location_anchor.replace("|", "\\|")
            lines.append(
                f"| `{ev.evidence_id}` | {src_esc} | `{ev.doc_date}` | `{anc_esc}` | "
                f"*{span_esc}* | `{ev.gate_verdicts}` |"
            )

        if self.master_rejection_rows:
            lines.extend(
                [
                    "",
                    "## Master Table C: Consolidated Rejected / Superseded Candidate Audit Log",
                    "| Section :: Slot ID | Candidate Evidence ID | Failure Code | Audit Detail |",
                    "| :--- | :--- | :--- | :--- |",
                ]
            )
            for rej in self.master_rejection_rows:
                det_esc = rej.detail.replace("|", "\\|")
                lines.append(
                    f"| `{rej.section_id}::{rej.slot_id}` | `{rej.evidence_id}` | "
                    f"`{rej.failure_code.value}` | {det_esc} |"
                )

        if self.master_provenance_edges:
            lines.extend(
                [
                    "",
                    "## Master Table D: Consolidated Provenance & Contradiction Graph",
                    "| Referencing Slot(s) | From Evidence ID | Relation | To Evidence ID | Audit Detail |",
                    "| :--- | :--- | :--- | :--- | :--- |",
                ]
            )
            for edge in self.master_provenance_edges:
                refs_disp = ", ".join(f"`{ref}`" for ref in edge.slot_refs)
                ed_esc = edge.detail.replace("|", "\\|")
                lines.append(
                    f"| {refs_disp} | `{edge.from_evidence_id}` | `{edge.relation.value}` | "
                    f"`{edge.to_evidence_id}` | {ed_esc} |"
                )

        return "\n".join(lines) + "\n"


def compile_country_dossier(
    section_deliverables: Sequence[ResolvedSectionDeliverable],
    *,
    dossier_title: str | None = None,
    min_pub_date: str | None = None,
) -> ResolvedCountryDossierDeliverable:
    """
    Roll up one or more `ResolvedSectionDeliverable` results for the same jurisdiction into a
    single `ResolvedCountryDossierDeliverable` with an executive summary matrix and deduplicated
    master Evidence, Rejection, and Provenance tables (`UD-026`, M12).
    """
    if not section_deliverables:
        raise ValueError("compile_country_dossier requires at least one ResolvedSectionDeliverable.")

    jur_label = section_deliverables[0].jurisdiction_label
    categories = {s.section_spec.taxonomy_category for s in section_deliverables}
    if dossier_title:
        resolved_title = dossier_title
    elif (
        len(section_deliverables) == 8
        and categories == {SectionTaxonomyCategory.FINCEN_NATIONAL_PRIORITY}
    ):
        resolved_title = "FinCEN AML/CFT National Priorities Country Risk Dossier"
    elif len(section_deliverables) >= 10 and len(categories) == 2:
        resolved_title = "Unified 10-Section Financial Crimes Country Risk Dossier"
    else:
        resolved_title = f"Financial Crimes Country Risk Dossier ({len(section_deliverables)} Sections)"

    rollup_rows: list[SectionRollupRow] = []
    raw_ev_count = 0
    master_ev_by_id: dict[str, EvidenceLedgerRow] = {}
    master_rejections: list[DossierRejectionAuditRow] = []
    seen_rej_keys: set[tuple[str, str, str, ValidationFailureCode]] = set()

    edge_refs_by_key: dict[tuple[str, ProvenanceRelation, str], list[str]] = {}
    edge_detail_by_key: dict[tuple[str, ProvenanceRelation, str], str] = {}
    master_inferences: dict[str, InferenceNode] = {}

    for idx, sec in enumerate(section_deliverables, start=1):
        spec = sec.section_spec
        if spec.fincen_priority_name:
            badge = f"FinCEN Priority: {spec.fincen_priority_name}"
        elif spec.taxonomy_category == SectionTaxonomyCategory.FINCEN_NATIONAL_PRIORITY:
            badge = "FinCEN Priority"
        else:
            badge = "Control Baseline"

        resolved_n = sum(1 for r in sec.matrix_rows if r.verdict == SlotVerdict.RESOLVED)
        absence_n = sum(1 for r in sec.matrix_rows if r.verdict == SlotVerdict.PROVEN_ABSENCE)
        contested_n = sum(1 for r in sec.matrix_rows if r.verdict == SlotVerdict.CONTESTED)
        gap_n = sum(1 for r in sec.matrix_rows if r.verdict == SlotVerdict.UNPUBLISHED_GAP)
        delta_n = sum(
            1 for r in sec.matrix_rows if "[WEB_DELTA_REQUIRED:" in r.validated_fact_claim
        )

        rollup_rows.append(
            SectionRollupRow(
                section_index=idx,
                section_id=spec.section_id,
                section_title=spec.title,
                taxonomy_badge=badge,
                active_slots=len(sec.matrix_rows),
                resolved_count=resolved_n,
                proven_absence_count=absence_n,
                contested_count=contested_n,
                unpublished_gap_count=gap_n,
                web_delta_flag_count=delta_n,
                unique_evidence_count=len(sec.evidence_rows),
            )
        )

        raw_ev_count += len(sec.evidence_rows)
        for ev in sec.evidence_rows:
            master_ev_by_id[ev.evidence_id] = _merge_evidence_ledger_row(
                master_ev_by_id.get(ev.evidence_id),
                ev,
            )

        for rej in sec.rejection_rows:
            rkey = (spec.section_id, rej.slot_id, rej.evidence_id, rej.failure_code)
            if rkey not in seen_rej_keys:
                seen_rej_keys.add(rkey)
                master_rejections.append(
                    DossierRejectionAuditRow(
                        section_id=spec.section_id,
                        slot_id=rej.slot_id,
                        evidence_id=rej.evidence_id,
                        failure_code=rej.failure_code,
                        detail=rej.detail,
                    )
                )

        for edge in sec.provenance_edges:
            ekey = (edge.from_evidence_id, edge.relation, edge.to_evidence_id)
            ref_label = f"{spec.section_id}::{edge.slot_id}"
            if ekey not in edge_refs_by_key:
                edge_refs_by_key[ekey] = [ref_label]
                edge_detail_by_key[ekey] = edge.detail
            elif ref_label not in edge_refs_by_key[ekey]:
                edge_refs_by_key[ekey].append(ref_label)

        for inf in sec.inference_nodes:
            master_inferences[inf.inference_id] = inf

    master_edges = tuple(
        DossierProvenanceEdge(
            slot_refs=tuple(refs),
            from_evidence_id=ekey[0],
            relation=ekey[1],
            to_evidence_id=ekey[2],
            detail=edge_detail_by_key[ekey],
        )
        for ekey, refs in edge_refs_by_key.items()
    )

    return ResolvedCountryDossierDeliverable(
        jurisdiction_label=jur_label,
        dossier_title=resolved_title,
        min_pub_date=min_pub_date,
        section_deliverables=tuple(section_deliverables),
        rollup_rows=tuple(rollup_rows),
        raw_evidence_row_count=raw_ev_count,
        master_evidence_rows=tuple(master_ev_by_id.values()),
        master_rejection_rows=tuple(master_rejections),
        master_provenance_edges=master_edges,
        master_inference_nodes=tuple(master_inferences.values()),
    )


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
        inference_out: list[InferenceNode] = []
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
            passing: list[tuple[CandidateClaim, str, str, str | None, JurisdictionLens | None]] = []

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
                    passing.append(
                        (cand, tl, badges, res.resolved_source_id, res.resolved_lens)
                    )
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
            unique_passing: list[tuple[CandidateClaim, str, str, str | None, JurisdictionLens | None]] = []
            seen_ev_ids: set[str] = set()
            for item in passing:
                if item[0].evidence_id not in seen_ev_ids:
                    seen_ev_ids.add(item[0].evidence_id)
                    unique_passing.append(item)
            passing = unique_passing

            # Emit `vouches_authority` edges whenever a passing claim came from a seeded domestic regulator
            for cand, _, _, res_src_id, res_lens in passing:
                if res_lens == JurisdictionLens.DOMESTIC_PRIMARY and res_src_id:
                    auth = self.validator.ledger_store.get_country_authority(res_src_id)
                    if auth is not None and auth.vouched_by_source_id:
                        voucher_ref = (
                            auth.vouched_evidence_ref
                            if (auth.vouched_evidence_ref and auth.vouched_evidence_ref.startswith("EV-"))
                            else f"EV-VOUCHER-{auth.vouched_by_source_id}:{auth.jurisdiction_iso}"
                        )
                        provenance_out.append(
                            ProvenanceEdge(
                                slot_id=slot.slot_id,
                                from_evidence_id=voucher_ref,
                                relation=ProvenanceRelation.VOUCHES_AUTHORITY,
                                to_evidence_id=cand.evidence_id,
                                detail=(
                                    f"{auth.vouched_by_source_id} vouches domestic Tier-{int(auth.tier)} "
                                    f"authority '{auth.agency_name}' ({auth.domain})"
                                ),
                            )
                        )

            primary_cand, primary_tl, _, _, _ = passing[0]
            has_contradiction = False

            for sec_cand, _, _, _, _ in passing[1:]:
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
                    f"[{c.evidence_id}] {c.fact_claim.strip()}" for c, _, _, _, _ in passing
                )
            elif primary_cand.claim_polarity.upper() == "PROVEN_ABSENCE":
                verdict = SlotVerdict.PROVEN_ABSENCE
                merged_claim = primary_cand.fact_claim
            else:
                verdict = SlotVerdict.RESOLVED
                merged_claim = primary_cand.fact_claim

            if len(passing) >= 2:
                inf_id = f"INF-{spec.section_id}:{slot.slot_id}"
                inf_rationale = (
                    "Multi-source contradiction preserved across conflicting authorities"
                    if has_contradiction
                    else "Multi-source corroboration across independent authorities"
                )
                inference_out.append(
                    InferenceNode(
                        inference_id=inf_id,
                        slot_id=slot.slot_id,
                        input_evidence_ids=tuple(c.evidence_id for c, _, _, _, _ in passing),
                        derived_verdict=verdict,
                        derived_claim=merged_claim,
                        rationale=inf_rationale,
                    )
                )
                for cand, _, _, _, _ in passing:
                    provenance_out.append(
                        ProvenanceEdge(
                            slot_id=slot.slot_id,
                            from_evidence_id=inf_id,
                            relation=ProvenanceRelation.CITES_UPSTREAM,
                            to_evidence_id=cand.evidence_id,
                            detail=inf_rationale,
                        )
                    )

            for cand, tl, badges, _, _ in passing:
                inc_row = EvidenceLedgerRow(
                    evidence_id=cand.evidence_id,
                    source_and_tier=f"{cand.source_label} · {tl.split(' · ')[0]}",
                    doc_date=cand.doc_date or "N/A",
                    location_anchor=cand.location_anchor,
                    verbatim_span=cand.verbatim_span,
                    gate_verdicts=badges,
                )
                evidence_out[cand.evidence_id] = _merge_evidence_ledger_row(
                    evidence_out.get(cand.evidence_id),
                    inc_row,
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
                    evidence_ids_display=", ".join(
                        f"`{c.evidence_id}`" for c, _, _, _, _ in passing
                    ),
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
            inference_nodes=tuple(inference_out),
        )
