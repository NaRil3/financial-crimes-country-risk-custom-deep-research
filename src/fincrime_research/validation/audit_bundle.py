"""
Portable, Machine-Verifiable JSON Audit Bundle Serializer & Loader (`UD-030`, Milestone M17).

Exports and verifies schema-versioned (`fincrime_audit_bundle.v1`) JSON Audit Bundles from either:
  - Live compiled `ResolvedCountryDossierDeliverable` / `ResolvedSectionDeliverable` instances, or
  - Immutable SQLite `AuditSpineStore` persisted runs (`run_id`).

Every JSON Audit Bundle embeds two cryptographic `SHA-256` digests:
  1. `header.deliverable_sha256`: `SHA-256` of the rendered prose-free Markdown deliverable.
  2. `payload_sha256`: Canonical `SHA-256` over the structured JSON payload (`header`,
     `rollup_rows`, `atomic_claims`, `master_evidence_rows`, `master_rejection_rows`,
     `master_provenance_edges`, and `master_inference_nodes`) for tamper-evident verification.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any, Mapping

from fincrime_research.models import (
    InferenceNode,
    LlmExecutionMode,
    ProvenanceRelation,
    SlotVerdict,
)
from fincrime_research.specs.subject_map import SectionTaxonomyCategory, SubjectMapSpec
from fincrime_research.validation.audit_spine import AuditRunRecord, PersistedAtomicClaim
from fincrime_research.validation.compiler import (
    DossierProvenanceEdge,
    DossierRejectionAuditRow,
    EvidenceLedgerRow,
    ResolvedCountryDossierDeliverable,
    ResolvedSectionDeliverable,
    SectionRollupRow,
    compile_country_dossier,
)
from fincrime_research.validation.gates import ValidationFailureCode

if TYPE_CHECKING:
    from fincrime_research.validation.audit_spine import AuditSpineStore

AUDIT_BUNDLE_SCHEMA_VERSION = "fincrime_audit_bundle.v1"

_SUPERSEDES_PAREN_RE = re.compile(r"\*\(supersedes\s+([^)]+)\)\*", re.IGNORECASE)
_EVIDENCE_ID_TOKEN_RE = re.compile(r"`(EV-[A-Za-z0-9_.:-]+)`|\b(EV-[A-Za-z0-9_.:-]+)\b")


def parse_evidence_ids_display(display: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """
    Split a `Table A` `evidence_ids_display` cell into:
      `(cited_evidence_ids, inline_superseded_evidence_ids)`.

    Example:
      "`EV-FATF-123` *(supersedes `EV-FATF-099`)*" -> (("EV-FATF-123",), ("EV-FATF-099",))
    """
    if not display or display.strip() in ("—", "-", "N/A"):
        return (), ()

    superseded: list[str] = []
    for match in _SUPERSEDES_PAREN_RE.finditer(display):
        inner = match.group(1)
        for tok_m in _EVIDENCE_ID_TOKEN_RE.finditer(inner):
            ev_id = tok_m.group(1) or tok_m.group(2)
            if ev_id and ev_id not in superseded:
                superseded.append(ev_id)

    stripped = _SUPERSEDES_PAREN_RE.sub("", display)
    cited: list[str] = []
    for tok_m in _EVIDENCE_ID_TOKEN_RE.finditer(stripped):
        ev_id = tok_m.group(1) or tok_m.group(2)
        if ev_id and ev_id not in cited:
            cited.append(ev_id)

    return tuple(cited), tuple(superseded)


def compute_bundle_payload_sha256(payload_without_digest: Mapping[str, Any]) -> str:
    """Compute canonical UTF-8 JSON `SHA-256` digest over all fields except `payload_sha256`."""
    canonical_obj = {k: v for k, v in payload_without_digest.items() if k != "payload_sha256"}
    canonical_bytes = json.dumps(
        canonical_obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical_bytes).hexdigest()


def verify_audit_bundle_dict(payload: Mapping[str, Any], *, strict: bool = False) -> bool:
    """
    Verify schema version and `payload_sha256` integrity of a parsed JSON Audit Bundle dictionary.

    When `strict=True`, raises `ValueError` with an explicit audit diagnostic if tampered or invalid.
    """
    schema_ver = payload.get("schema_version")
    if schema_ver != AUDIT_BUNDLE_SCHEMA_VERSION:
        if strict:
            raise ValueError(
                f"Unsupported audit bundle schema_version: {schema_ver!r} "
                f"(expected {AUDIT_BUNDLE_SCHEMA_VERSION!r})."
            )
        return False

    recorded_digest = payload.get("payload_sha256")
    if not isinstance(recorded_digest, str) or len(recorded_digest) != 64:
        if strict:
            raise ValueError("Missing or malformed 64-char hex 'payload_sha256' in audit bundle.")
        return False

    expected_digest = compute_bundle_payload_sha256(payload)
    matched = hmac.compare_digest(recorded_digest, expected_digest)
    if not matched and strict:
        raise ValueError(
            f"Audit bundle payload_sha256 mismatch (recorded={recorded_digest[:12]}..., "
            f"computed={expected_digest[:12]}...): bundle payload was modified."
        )
    return matched


@dataclass(frozen=True)
class AuditBundleSnapshot:
    """
    In-memory immutable representation of a portable JSON Audit Bundle (`Table 0`–`D` + graph nodes).
    """

    schema_version: str
    run_record: AuditRunRecord
    rollup_rows: tuple[SectionRollupRow, ...]
    atomic_claims: tuple[PersistedAtomicClaim, ...]
    master_evidence_rows: tuple[EvidenceLedgerRow, ...]
    master_rejection_rows: tuple[DossierRejectionAuditRow, ...]
    master_provenance_edges: tuple[DossierProvenanceEdge, ...]
    master_inference_nodes: tuple[InferenceNode, ...]
    payload_sha256: str

    def _unsigned_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "header": {
                "run_id": self.run_record.run_id,
                "created_at": self.run_record.created_at,
                "jurisdiction_label": self.run_record.jurisdiction_label,
                "dossier_title": self.run_record.dossier_title,
                "min_pub_date": self.run_record.min_pub_date,
                "llm_mode": self.run_record.llm_mode,
                "section_count": self.run_record.section_count,
                "active_slot_count": self.run_record.active_slot_count,
                "unique_evidence_count": self.run_record.unique_evidence_count,
                "deliverable_sha256": self.run_record.deliverable_sha256,
            },
            "rollup_rows": [
                {
                    "section_index": r.section_index,
                    "section_id": r.section_id,
                    "section_title": r.section_title,
                    "taxonomy_badge": r.taxonomy_badge,
                    "active_slots": r.active_slots,
                    "resolved_count": r.resolved_count,
                    "proven_absence_count": r.proven_absence_count,
                    "contested_count": r.contested_count,
                    "unpublished_gap_count": r.unpublished_gap_count,
                    "web_delta_flag_count": r.web_delta_flag_count,
                    "unique_evidence_count": r.unique_evidence_count,
                }
                for r in self.rollup_rows
            ],
            "atomic_claims": [
                self._serialize_claim(c)
                for c in self.atomic_claims
            ],
            "master_evidence_rows": [
                {
                    "evidence_id": ev.evidence_id,
                    "source_and_tier": ev.source_and_tier,
                    "doc_date": ev.doc_date,
                    "location_anchor": ev.location_anchor,
                    "verbatim_span": ev.verbatim_span,
                    "gate_verdicts": ev.gate_verdicts,
                }
                for ev in self.master_evidence_rows
            ],
            "master_rejection_rows": [
                {
                    "section_id": rej.section_id,
                    "slot_id": rej.slot_id,
                    "evidence_id": rej.evidence_id,
                    "failure_code": rej.failure_code.value,
                    "detail": rej.detail,
                }
                for rej in self.master_rejection_rows
            ],
            "master_provenance_edges": [
                {
                    "slot_refs": list(edge.slot_refs),
                    "from_evidence_id": edge.from_evidence_id,
                    "relation": edge.relation.value,
                    "to_evidence_id": edge.to_evidence_id,
                    "detail": edge.detail,
                }
                for edge in self.master_provenance_edges
            ],
            "master_inference_nodes": [
                {
                    "inference_id": inf.inference_id,
                    "slot_id": inf.slot_id,
                    "input_evidence_ids": list(inf.input_evidence_ids),
                    "derived_verdict": inf.derived_verdict.value,
                    "derived_claim": inf.derived_claim,
                    "rationale": inf.rationale,
                }
                for inf in self.master_inference_nodes
            ],
        }

    @staticmethod
    def _serialize_claim(claim: PersistedAtomicClaim) -> dict[str, Any]:
        cited_ids, superseded_ids = parse_evidence_ids_display(claim.evidence_ids_display)
        return {
            "section_id": claim.section_id,
            "slot_id": claim.slot_id,
            "claim_class": claim.claim_class,
            "required_subject": claim.required_subject,
            "validated_fact_claim": claim.validated_fact_claim,
            "effective_as_of": claim.effective_as_of,
            "tier_and_lens": claim.tier_and_lens,
            "verdict": claim.verdict.value,
            "evidence_ids_display": claim.evidence_ids_display,
            "cited_evidence_ids": list(cited_ids),
            "superseded_evidence_ids": list(superseded_ids),
        }

    def to_dict(self) -> dict[str, Any]:
        payload = self._unsigned_dict()
        payload["payload_sha256"] = self.payload_sha256
        return payload

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False) + "\n"

    def verify_integrity(self) -> bool:
        expected = compute_bundle_payload_sha256(self._unsigned_dict())
        return hmac.compare_digest(self.payload_sha256, expected)


def _finalize_bundle(
    *,
    run_record: AuditRunRecord,
    rollup_rows: tuple[SectionRollupRow, ...],
    atomic_claims: tuple[PersistedAtomicClaim, ...],
    master_evidence_rows: tuple[EvidenceLedgerRow, ...],
    master_rejection_rows: tuple[DossierRejectionAuditRow, ...],
    master_provenance_edges: tuple[DossierProvenanceEdge, ...],
    master_inference_nodes: tuple[InferenceNode, ...],
) -> AuditBundleSnapshot:
    provisional = AuditBundleSnapshot(
        schema_version=AUDIT_BUNDLE_SCHEMA_VERSION,
        run_record=run_record,
        rollup_rows=rollup_rows,
        atomic_claims=atomic_claims,
        master_evidence_rows=master_evidence_rows,
        master_rejection_rows=master_rejection_rows,
        master_provenance_edges=master_provenance_edges,
        master_inference_nodes=master_inference_nodes,
        payload_sha256="",
    )
    digest = compute_bundle_payload_sha256(provisional._unsigned_dict())
    return AuditBundleSnapshot(
        schema_version=AUDIT_BUNDLE_SCHEMA_VERSION,
        run_record=run_record,
        rollup_rows=rollup_rows,
        atomic_claims=atomic_claims,
        master_evidence_rows=master_evidence_rows,
        master_rejection_rows=master_rejection_rows,
        master_provenance_edges=master_provenance_edges,
        master_inference_nodes=master_inference_nodes,
        payload_sha256=digest,
    )


def build_audit_bundle_from_dossier(
    dossier: ResolvedCountryDossierDeliverable,
    *,
    run_record: AuditRunRecord | None = None,
    llm_mode: LlmExecutionMode | str = LlmExecutionMode.OFFLINE,
    markdown_override: str | None = None,
) -> AuditBundleSnapshot:
    """Build a `SHA-256`-attested `AuditBundleSnapshot` directly from a compiled dossier."""
    md_text = markdown_override if markdown_override is not None else dossier.to_markdown()
    sha256_hex = hashlib.sha256(md_text.encode("utf-8")).hexdigest()
    mode_str = llm_mode.value if isinstance(llm_mode, LlmExecutionMode) else str(llm_mode)

    if run_record is None:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        synthetic_run_id = f"BUNDLE-{now_iso[:10].replace('-', '')}-{sha256_hex[:10]}"
        total_slots = sum(len(sec.matrix_rows) for sec in dossier.section_deliverables)
        header = AuditRunRecord(
            run_id=synthetic_run_id,
            created_at=now_iso,
            jurisdiction_label=dossier.jurisdiction_label,
            dossier_title=dossier.dossier_title,
            min_pub_date=dossier.min_pub_date,
            llm_mode=mode_str,
            section_count=len(dossier.section_deliverables),
            active_slot_count=total_slots,
            unique_evidence_count=len(dossier.master_evidence_rows),
            deliverable_sha256=sha256_hex,
        )
    else:
        header = run_record

    claims: list[PersistedAtomicClaim] = []
    for sec in dossier.section_deliverables:
        slots_map = sec.section_spec.slot_by_id()
        for row in sec.matrix_rows:
            slot_spec = slots_map.get(row.slot_id)
            if row.verdict == SlotVerdict.PROVEN_ABSENCE:
                claim_cls = "proven_absence"
            elif row.verdict == SlotVerdict.CONTESTED:
                claim_cls = "derived_inference"
            elif slot_spec is not None:
                claim_cls = slot_spec.slot_class.value
            else:
                claim_cls = "statutory"

            claims.append(
                PersistedAtomicClaim(
                    run_id=header.run_id,
                    section_id=sec.section_spec.section_id,
                    slot_id=row.slot_id,
                    claim_class=claim_cls,
                    required_subject=row.required_subject,
                    validated_fact_claim=row.validated_fact_claim,
                    effective_as_of=row.effective_as_of,
                    tier_and_lens=row.tier_and_lens,
                    verdict=row.verdict,
                    evidence_ids_display=row.evidence_ids_display,
                )
            )
    claims.sort(key=lambda c: (c.section_id, c.slot_id))
    ev_sorted = tuple(sorted(dossier.master_evidence_rows, key=lambda e: e.evidence_id))
    inf_sorted = tuple(sorted(dossier.master_inference_nodes, key=lambda i: i.inference_id))

    return _finalize_bundle(
        run_record=header,
        rollup_rows=dossier.rollup_rows,
        atomic_claims=tuple(claims),
        master_evidence_rows=ev_sorted,
        master_rejection_rows=dossier.master_rejection_rows,
        master_provenance_edges=dossier.master_provenance_edges,
        master_inference_nodes=inf_sorted,
    )


def build_audit_bundle_from_section(
    deliverable: ResolvedSectionDeliverable,
    *,
    min_pub_date: str | None = None,
    run_record: AuditRunRecord | None = None,
    llm_mode: LlmExecutionMode | str = LlmExecutionMode.OFFLINE,
) -> AuditBundleSnapshot:
    """Build a `SHA-256`-attested `AuditBundleSnapshot` from a single-section deliverable."""
    dossier = compile_country_dossier(
        (deliverable,),
        dossier_title=deliverable.section_spec.title,
        min_pub_date=min_pub_date,
    )
    return build_audit_bundle_from_dossier(
        dossier,
        run_record=run_record,
        llm_mode=llm_mode,
        markdown_override=deliverable.to_markdown(),
    )


def _reconstruct_rollup_rows_from_claims(
    claims: tuple[PersistedAtomicClaim, ...],
    specs_by_id: Mapping[str, SubjectMapSpec] | None = None,
) -> tuple[SectionRollupRow, ...]:
    """Reconstruct `Table 0` `SectionRollupRow` summaries from persisted `PersistedAtomicClaim` rows."""
    by_sec: dict[str, list[PersistedAtomicClaim]] = {}
    for clm in claims:
        by_sec.setdefault(clm.section_id, []).append(clm)

    ordered_sec_ids: list[str]
    if specs_by_id:
        known = [sid for sid in specs_by_id if sid in by_sec]
        remaining = sorted(sid for sid in by_sec if sid not in specs_by_id)
        ordered_sec_ids = known + remaining
    else:
        ordered_sec_ids = sorted(by_sec)

    rollups: list[SectionRollupRow] = []
    for idx, sec_id in enumerate(ordered_sec_ids, start=1):
        sec_claims = by_sec[sec_id]
        spec = specs_by_id.get(sec_id) if specs_by_id else None
        if spec is not None:
            sec_title = spec.title
            if spec.fincen_priority_name:
                badge = f"FinCEN Priority: {spec.fincen_priority_name}"
            elif spec.taxonomy_category == SectionTaxonomyCategory.FINCEN_NATIONAL_PRIORITY:
                badge = "FinCEN Priority"
            else:
                badge = "Control Baseline"
        else:
            sec_title = sec_id.replace("_", " ").title()
            badge = "FinCEN Priority" if sec_id.startswith("fincen_") else "Control Baseline"

        sec_ev_ids: set[str] = set()
        for c in sec_claims:
            cited, _ = parse_evidence_ids_display(c.evidence_ids_display)
            sec_ev_ids.update(cited)

        rollups.append(
            SectionRollupRow(
                section_index=idx,
                section_id=sec_id,
                section_title=sec_title,
                taxonomy_badge=badge,
                active_slots=len(sec_claims),
                resolved_count=sum(1 for c in sec_claims if c.verdict == SlotVerdict.RESOLVED),
                proven_absence_count=sum(
                    1 for c in sec_claims if c.verdict == SlotVerdict.PROVEN_ABSENCE
                ),
                contested_count=sum(1 for c in sec_claims if c.verdict == SlotVerdict.CONTESTED),
                unpublished_gap_count=sum(
                    1 for c in sec_claims if c.verdict == SlotVerdict.UNPUBLISHED_GAP
                ),
                web_delta_flag_count=sum(
                    1 for c in sec_claims if "[WEB_DELTA_REQUIRED:" in c.validated_fact_claim
                ),
                unique_evidence_count=len(sec_ev_ids),
            )
        )
    return tuple(rollups)


def build_audit_bundle_from_spine(
    store: AuditSpineStore,
    run_id: str,
    *,
    specs_by_id: Mapping[str, SubjectMapSpec] | None = None,
) -> AuditBundleSnapshot:
    """Reconstruct a complete `AuditBundleSnapshot` from an immutable `AuditSpineStore` `run_id`."""
    run_rec = store.get_run(run_id)
    if run_rec is None:
        raise KeyError(f"Run ID {run_id!r} not found in AuditSpineStore.")

    claims = tuple(store.get_atomic_claims(run_id))
    evidence = tuple(store.get_evidence_anchors(run_id))
    rejections = tuple(store.get_rejections(run_id))
    edges = tuple(store.get_provenance_edges(run_id))
    inferences = tuple(store.get_inference_nodes(run_id))
    rollups = _reconstruct_rollup_rows_from_claims(claims, specs_by_id=specs_by_id)

    return _finalize_bundle(
        run_record=run_rec,
        rollup_rows=rollups,
        atomic_claims=claims,
        master_evidence_rows=evidence,
        master_rejection_rows=rejections,
        master_provenance_edges=edges,
        master_inference_nodes=inferences,
    )


def audit_bundle_from_dict(
    payload: Mapping[str, Any],
    *,
    verify_digest: bool = True,
) -> AuditBundleSnapshot:
    """Deserialize and optionally cryptographically verify an `AuditBundleSnapshot` from a dict."""
    if verify_digest:
        verify_audit_bundle_dict(payload, strict=True)
    elif payload.get("schema_version") != AUDIT_BUNDLE_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported audit bundle schema_version: {payload.get('schema_version')!r}."
        )

    hdr = payload["header"]
    run_rec = AuditRunRecord(
        run_id=str(hdr["run_id"]),
        created_at=str(hdr["created_at"]),
        jurisdiction_label=str(hdr["jurisdiction_label"]),
        dossier_title=str(hdr["dossier_title"]),
        min_pub_date=str(hdr["min_pub_date"]) if hdr.get("min_pub_date") is not None else None,
        llm_mode=str(hdr["llm_mode"]),
        section_count=int(hdr["section_count"]),
        active_slot_count=int(hdr["active_slot_count"]),
        unique_evidence_count=int(hdr["unique_evidence_count"]),
        deliverable_sha256=str(hdr["deliverable_sha256"]),
    )

    rollups = tuple(
        SectionRollupRow(
            section_index=int(r["section_index"]),
            section_id=str(r["section_id"]),
            section_title=str(r["section_title"]),
            taxonomy_badge=str(r["taxonomy_badge"]),
            active_slots=int(r["active_slots"]),
            resolved_count=int(r["resolved_count"]),
            proven_absence_count=int(r["proven_absence_count"]),
            contested_count=int(r["contested_count"]),
            unpublished_gap_count=int(r["unpublished_gap_count"]),
            web_delta_flag_count=int(r["web_delta_flag_count"]),
            unique_evidence_count=int(r["unique_evidence_count"]),
        )
        for r in (payload.get("rollup_rows") or [])
    )

    claims = tuple(
        PersistedAtomicClaim(
            run_id=run_rec.run_id,
            section_id=str(c["section_id"]),
            slot_id=str(c["slot_id"]),
            claim_class=str(c["claim_class"]),
            required_subject=str(c["required_subject"]),
            validated_fact_claim=str(c["validated_fact_claim"]),
            effective_as_of=str(c["effective_as_of"]),
            tier_and_lens=str(c["tier_and_lens"]),
            verdict=SlotVerdict(str(c["verdict"])),
            evidence_ids_display=str(c["evidence_ids_display"]),
        )
        for c in (payload.get("atomic_claims") or [])
    )

    evidence = tuple(
        EvidenceLedgerRow(
            evidence_id=str(ev["evidence_id"]),
            source_and_tier=str(ev["source_and_tier"]),
            doc_date=str(ev["doc_date"]),
            location_anchor=str(ev["location_anchor"]),
            verbatim_span=str(ev["verbatim_span"]),
            gate_verdicts=str(ev["gate_verdicts"]),
        )
        for ev in (payload.get("master_evidence_rows") or [])
    )

    rejections = tuple(
        DossierRejectionAuditRow(
            section_id=str(rej["section_id"]),
            slot_id=str(rej["slot_id"]),
            evidence_id=str(rej["evidence_id"]),
            failure_code=ValidationFailureCode(str(rej["failure_code"])),
            detail=str(rej["detail"]),
        )
        for rej in (payload.get("master_rejection_rows") or [])
    )

    edges = tuple(
        DossierProvenanceEdge(
            slot_refs=tuple(str(x) for x in (edge.get("slot_refs") or [])),
            from_evidence_id=str(edge["from_evidence_id"]),
            relation=ProvenanceRelation(str(edge["relation"])),
            to_evidence_id=str(edge["to_evidence_id"]),
            detail=str(edge["detail"]),
        )
        for edge in (payload.get("master_provenance_edges") or [])
    )

    inferences = tuple(
        InferenceNode(
            inference_id=str(inf["inference_id"]),
            slot_id=str(inf["slot_id"]),
            input_evidence_ids=tuple(str(x) for x in (inf.get("input_evidence_ids") or [])),
            derived_verdict=SlotVerdict(str(inf["derived_verdict"])),
            derived_claim=str(inf["derived_claim"]),
            rationale=str(inf["rationale"]),
        )
        for inf in (payload.get("master_inference_nodes") or [])
    )

    recorded_sha = str(payload.get("payload_sha256") or "")
    if not recorded_sha:
        return _finalize_bundle(
            run_record=run_rec,
            rollup_rows=rollups,
            atomic_claims=claims,
            master_evidence_rows=evidence,
            master_rejection_rows=rejections,
            master_provenance_edges=edges,
            master_inference_nodes=inferences,
        )

    return AuditBundleSnapshot(
        schema_version=str(payload["schema_version"]),
        run_record=run_rec,
        rollup_rows=rollups,
        atomic_claims=claims,
        master_evidence_rows=evidence,
        master_rejection_rows=rejections,
        master_provenance_edges=edges,
        master_inference_nodes=inferences,
        payload_sha256=recorded_sha,
    )


def export_audit_bundle_json(bundle: AuditBundleSnapshot, output_path: Path | str) -> Path:
    """Write an `AuditBundleSnapshot` to disk as formatted UTF-8 JSON."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(bundle.to_json(indent=2), encoding="utf-8")
    return out


def load_audit_bundle_json(
    input_path: Path | str,
    *,
    verify_digest: bool = True,
) -> AuditBundleSnapshot:
    """Load and cryptographically verify a JSON Audit Bundle file from disk."""
    raw = json.loads(Path(input_path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("JSON Audit Bundle root must be a JSON object.")
    return audit_bundle_from_dict(raw, verify_digest=verify_digest)
