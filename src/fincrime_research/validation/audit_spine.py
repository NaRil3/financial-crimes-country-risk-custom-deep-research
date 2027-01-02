"""
Immutable SQLite Audit Spine Store (`docs/architecture.md` §2, `UD-028`, Milestone M16).

Persists the compiled Audit Spine primitives across single-section and unified 10-section
Country Risk Dossier runs:
  - `audit_runs`: immutable run metadata, jurisdiction, cutoff date, LLM execution mode, and
    `SHA-256` digest of the compiled Markdown deliverable.
  - `audit_evidence_anchors`: deduplicated `EvidenceLedgerRow` anchored spans cited by the run.
  - `audit_atomic_claims`: every slot verdict (`RESOLVED`, `PROVEN_ABSENCE`, `CONTESTED`,
    `UNPUBLISHED_GAP`), claim class (`slot_class`), validated fact claim, and cited `EV-*` IDs.
  - `audit_rejection_log`: every rejected/superseded candidate attempt (`Table C`).
  - `audit_provenance_edges`: every directed provenance edge (`supports`, `contradicts`,
    `supersedes`, `vouches_authority`, `cites_upstream`).
  - `audit_inference_nodes`: every multi-source `InferenceNode([Claim A, Claim B] -> Claim C)`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import TYPE_CHECKING, Mapping
import uuid

from fincrime_research.ledger.iso_matcher import resolve_country_label_to_iso
from fincrime_research.models import InferenceNode, LlmExecutionMode, ProvenanceRelation, SlotVerdict
from fincrime_research.validation.compiler import (
    DossierProvenanceEdge,
    DossierRejectionAuditRow,
    EvidenceLedgerRow,
    ResolvedCountryDossierDeliverable,
    ResolvedSectionDeliverable,
    compile_country_dossier,
)

if TYPE_CHECKING:
    from fincrime_research.specs.subject_map import SubjectMapSpec
    from fincrime_research.validation.audit_bundle import AuditBundleSnapshot

_AUDIT_SPINE_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS audit_runs (
    run_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    jurisdiction_label TEXT NOT NULL,
    dossier_title TEXT NOT NULL,
    min_pub_date TEXT,
    llm_mode TEXT NOT NULL,
    section_count INTEGER NOT NULL,
    active_slot_count INTEGER NOT NULL,
    unique_evidence_count INTEGER NOT NULL,
    deliverable_sha256 TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_evidence_anchors (
    run_id TEXT NOT NULL REFERENCES audit_runs(run_id) ON DELETE CASCADE,
    evidence_id TEXT NOT NULL,
    source_and_tier TEXT NOT NULL,
    doc_date TEXT NOT NULL,
    location_anchor TEXT NOT NULL,
    verbatim_span TEXT NOT NULL,
    gate_verdicts TEXT NOT NULL,
    PRIMARY KEY (run_id, evidence_id)
);

CREATE TABLE IF NOT EXISTS audit_atomic_claims (
    run_id TEXT NOT NULL REFERENCES audit_runs(run_id) ON DELETE CASCADE,
    section_id TEXT NOT NULL,
    slot_id TEXT NOT NULL,
    claim_class TEXT NOT NULL,
    required_subject TEXT NOT NULL,
    validated_fact_claim TEXT NOT NULL,
    effective_as_of TEXT NOT NULL,
    tier_and_lens TEXT NOT NULL,
    verdict TEXT NOT NULL,
    evidence_ids_display TEXT NOT NULL,
    PRIMARY KEY (run_id, section_id, slot_id)
);

CREATE TABLE IF NOT EXISTS audit_rejection_log (
    rejection_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES audit_runs(run_id) ON DELETE CASCADE,
    section_id TEXT NOT NULL,
    slot_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    failure_code TEXT NOT NULL,
    detail TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_provenance_edges (
    edge_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES audit_runs(run_id) ON DELETE CASCADE,
    slot_refs_json TEXT NOT NULL,
    from_evidence_id TEXT NOT NULL,
    relation TEXT NOT NULL,
    to_evidence_id TEXT NOT NULL,
    detail TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_inference_nodes (
    run_id TEXT NOT NULL REFERENCES audit_runs(run_id) ON DELETE CASCADE,
    inference_id TEXT NOT NULL,
    slot_id TEXT NOT NULL,
    input_evidence_ids_json TEXT NOT NULL,
    derived_verdict TEXT NOT NULL,
    derived_claim TEXT NOT NULL,
    rationale TEXT NOT NULL,
    PRIMARY KEY (run_id, inference_id)
);

CREATE INDEX IF NOT EXISTS idx_audit_runs_jur ON audit_runs(jurisdiction_label, created_at DESC);
"""


@dataclass(frozen=True)
class AuditRunRecord:
    """Immutable metadata header for one persisted Audit Spine execution."""

    run_id: str
    created_at: str
    jurisdiction_label: str
    dossier_title: str
    min_pub_date: str | None
    llm_mode: str
    section_count: int
    active_slot_count: int
    unique_evidence_count: int
    deliverable_sha256: str


@dataclass(frozen=True)
class PersistedAtomicClaim:
    """Persisted `Atomic Claim` row read back from `audit_atomic_claims`."""

    run_id: str
    section_id: str
    slot_id: str
    claim_class: str
    required_subject: str
    validated_fact_claim: str
    effective_as_of: str
    tier_and_lens: str
    verdict: SlotVerdict
    evidence_ids_display: str


class AuditSpineStore:
    """SQLite persistence layer for immutable compiled Audit Spine runs (`docs/architecture.md` §2)."""

    def __init__(self, db_path: Path | str = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL;")
        self._conn.executescript(_AUDIT_SPINE_SCHEMA_SQL)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> AuditSpineStore:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def record_dossier_run(
        self,
        dossier: ResolvedCountryDossierDeliverable,
        *,
        llm_mode: LlmExecutionMode | str = LlmExecutionMode.OFFLINE,
        markdown_override: str | None = None,
    ) -> AuditRunRecord:
        """Persist a compiled `ResolvedCountryDossierDeliverable` and all child Audit Spine primitives."""
        md_text = markdown_override if markdown_override is not None else dossier.to_markdown()
        sha256_hex = hashlib.sha256(md_text.encode("utf-8")).hexdigest()
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        run_id = f"RUN-{now_iso[:10].replace('-', '')}-{sha256_hex[:10]}-{uuid.uuid4().hex[:6]}"
        mode_str = llm_mode.value if isinstance(llm_mode, LlmExecutionMode) else str(llm_mode)
        total_slots = sum(len(sec.matrix_rows) for sec in dossier.section_deliverables)

        run_rec = AuditRunRecord(
            run_id=run_id,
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

        with self._conn:
            self._conn.execute(
                """
                INSERT INTO audit_runs (
                    run_id, created_at, jurisdiction_label, dossier_title, min_pub_date,
                    llm_mode, section_count, active_slot_count, unique_evidence_count, deliverable_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_rec.run_id,
                    run_rec.created_at,
                    run_rec.jurisdiction_label,
                    run_rec.dossier_title,
                    run_rec.min_pub_date,
                    run_rec.llm_mode,
                    run_rec.section_count,
                    run_rec.active_slot_count,
                    run_rec.unique_evidence_count,
                    run_rec.deliverable_sha256,
                ),
            )

            for ev in dossier.master_evidence_rows:
                self._conn.execute(
                    """
                    INSERT INTO audit_evidence_anchors (
                        run_id, evidence_id, source_and_tier, doc_date,
                        location_anchor, verbatim_span, gate_verdicts
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        ev.evidence_id,
                        ev.source_and_tier,
                        ev.doc_date,
                        ev.location_anchor,
                        ev.verbatim_span,
                        ev.gate_verdicts,
                    ),
                )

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

                    self._conn.execute(
                        """
                        INSERT INTO audit_atomic_claims (
                            run_id, section_id, slot_id, claim_class, required_subject,
                            validated_fact_claim, effective_as_of, tier_and_lens, verdict, evidence_ids_display
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            run_id,
                            sec.section_spec.section_id,
                            row.slot_id,
                            claim_cls,
                            row.required_subject,
                            row.validated_fact_claim,
                            row.effective_as_of,
                            row.tier_and_lens,
                            row.verdict.value,
                            row.evidence_ids_display,
                        ),
                    )

            for rej in dossier.master_rejection_rows:
                self._conn.execute(
                    """
                    INSERT INTO audit_rejection_log (
                        run_id, section_id, slot_id, evidence_id, failure_code, detail
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        rej.section_id,
                        rej.slot_id,
                        rej.evidence_id,
                        rej.failure_code.value,
                        rej.detail,
                    ),
                )

            for edge in dossier.master_provenance_edges:
                self._conn.execute(
                    """
                    INSERT INTO audit_provenance_edges (
                        run_id, slot_refs_json, from_evidence_id, relation, to_evidence_id, detail
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        json.dumps(list(edge.slot_refs)),
                        edge.from_evidence_id,
                        edge.relation.value,
                        edge.to_evidence_id,
                        edge.detail,
                    ),
                )

            for inf in dossier.master_inference_nodes:
                self._conn.execute(
                    """
                    INSERT INTO audit_inference_nodes (
                        run_id, inference_id, slot_id, input_evidence_ids_json,
                        derived_verdict, derived_claim, rationale
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        inf.inference_id,
                        inf.slot_id,
                        json.dumps(list(inf.input_evidence_ids)),
                        inf.derived_verdict.value,
                        inf.derived_claim,
                        inf.rationale,
                    ),
                )

        return run_rec

    def record_section_run(
        self,
        deliverable: ResolvedSectionDeliverable,
        *,
        min_pub_date: str | None = None,
        llm_mode: LlmExecutionMode | str = LlmExecutionMode.OFFLINE,
    ) -> AuditRunRecord:
        """Persist a single-section `ResolvedSectionDeliverable` into the SQLite Audit Spine."""
        dossier = compile_country_dossier(
            (deliverable,),
            dossier_title=deliverable.section_spec.title,
            min_pub_date=min_pub_date,
        )
        return self.record_dossier_run(
            dossier,
            llm_mode=llm_mode,
            markdown_override=deliverable.to_markdown(),
        )

    def get_run(self, run_id: str) -> AuditRunRecord | None:
        r = self._conn.execute("SELECT * FROM audit_runs WHERE run_id = ?", (run_id,)).fetchone()
        if r is None:
            return None
        return AuditRunRecord(
            run_id=r["run_id"],
            created_at=r["created_at"],
            jurisdiction_label=r["jurisdiction_label"],
            dossier_title=r["dossier_title"],
            min_pub_date=r["min_pub_date"],
            llm_mode=r["llm_mode"],
            section_count=int(r["section_count"]),
            active_slot_count=int(r["active_slot_count"]),
            unique_evidence_count=int(r["unique_evidence_count"]),
            deliverable_sha256=r["deliverable_sha256"],
        )

    def list_runs(self, limit: int = 20) -> list[AuditRunRecord]:
        rows = self._conn.execute(
            "SELECT * FROM audit_runs ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            AuditRunRecord(
                run_id=r["run_id"],
                created_at=r["created_at"],
                jurisdiction_label=r["jurisdiction_label"],
                dossier_title=r["dossier_title"],
                min_pub_date=r["min_pub_date"],
                llm_mode=r["llm_mode"],
                section_count=int(r["section_count"]),
                active_slot_count=int(r["active_slot_count"]),
                unique_evidence_count=int(r["unique_evidence_count"]),
                deliverable_sha256=r["deliverable_sha256"],
            )
            for r in rows
        ]

    def get_atomic_claims(self, run_id: str) -> list[PersistedAtomicClaim]:
        rows = self._conn.execute(
            "SELECT * FROM audit_atomic_claims WHERE run_id = ? ORDER BY section_id, slot_id",
            (run_id,),
        ).fetchall()
        return [
            PersistedAtomicClaim(
                run_id=r["run_id"],
                section_id=r["section_id"],
                slot_id=r["slot_id"],
                claim_class=r["claim_class"],
                required_subject=r["required_subject"],
                validated_fact_claim=r["validated_fact_claim"],
                effective_as_of=r["effective_as_of"],
                tier_and_lens=r["tier_and_lens"],
                verdict=SlotVerdict(r["verdict"]),
                evidence_ids_display=r["evidence_ids_display"],
            )
            for r in rows
        ]

    def get_provenance_edges(self, run_id: str) -> list[DossierProvenanceEdge]:
        rows = self._conn.execute(
            "SELECT * FROM audit_provenance_edges WHERE run_id = ? ORDER BY edge_seq ASC",
            (run_id,),
        ).fetchall()
        return [
            DossierProvenanceEdge(
                slot_refs=tuple(json.loads(r["slot_refs_json"])),
                from_evidence_id=r["from_evidence_id"],
                relation=ProvenanceRelation(r["relation"]),
                to_evidence_id=r["to_evidence_id"],
                detail=r["detail"],
            )
            for r in rows
        ]

    def get_inference_nodes(self, run_id: str) -> list[InferenceNode]:
        rows = self._conn.execute(
            "SELECT * FROM audit_inference_nodes WHERE run_id = ? ORDER BY inference_id ASC",
            (run_id,),
        ).fetchall()
        return [
            InferenceNode(
                inference_id=r["inference_id"],
                slot_id=r["slot_id"],
                input_evidence_ids=tuple(json.loads(r["input_evidence_ids_json"])),
                derived_verdict=SlotVerdict(r["derived_verdict"]),
                derived_claim=r["derived_claim"],
                rationale=r["rationale"],
            )
            for r in rows
        ]

    def get_evidence_anchors(self, run_id: str) -> list[EvidenceLedgerRow]:
        rows = self._conn.execute(
            "SELECT * FROM audit_evidence_anchors WHERE run_id = ? ORDER BY evidence_id ASC",
            (run_id,),
        ).fetchall()
        return [
            EvidenceLedgerRow(
                evidence_id=r["evidence_id"],
                source_and_tier=r["source_and_tier"],
                doc_date=r["doc_date"],
                location_anchor=r["location_anchor"],
                verbatim_span=r["verbatim_span"],
                gate_verdicts=r["gate_verdicts"],
            )
            for r in rows
        ]

    def get_rejections(self, run_id: str) -> list[DossierRejectionAuditRow]:
        from fincrime_research.validation.gates import ValidationFailureCode

        rows = self._conn.execute(
            "SELECT * FROM audit_rejection_log WHERE run_id = ? ORDER BY rejection_seq ASC",
            (run_id,),
        ).fetchall()
        return [
            DossierRejectionAuditRow(
                section_id=r["section_id"],
                slot_id=r["slot_id"],
                evidence_id=r["evidence_id"],
                failure_code=ValidationFailureCode(r["failure_code"]),
                detail=r["detail"],
            )
            for r in rows
        ]

    def list_runs_for_jurisdiction(
        self,
        jurisdiction_query: str,
        limit: int = 20,
    ) -> list[AuditRunRecord]:
        """
        Return persisted `AuditRunRecord` entries matching `jurisdiction_query`
        (accepts full label `'Panama (PA)'`, ISO-2 `'PA'`, ISO-3 `'PAN'`, or country name `'Panama'`),
        newest run first (`created_at DESC, rowid DESC`).
        """
        q_clean = jurisdiction_query.strip()
        if not q_clean:
            return []
        resolved_iso = resolve_country_label_to_iso(q_clean) or q_clean.upper()
        iso_suffix = f"({resolved_iso.upper()})"
        q_low = q_clean.lower()

        rows = self._conn.execute(
            "SELECT * FROM audit_runs ORDER BY created_at DESC, rowid DESC"
        ).fetchall()
        matched: list[AuditRunRecord] = []
        for r in rows:
            lbl = str(r["jurisdiction_label"])
            if (
                lbl.lower() == q_low
                or lbl.upper().endswith(iso_suffix)
                or lbl.upper() == resolved_iso.upper()
            ):
                matched.append(
                    AuditRunRecord(
                        run_id=r["run_id"],
                        created_at=r["created_at"],
                        jurisdiction_label=lbl,
                        dossier_title=r["dossier_title"],
                        min_pub_date=r["min_pub_date"],
                        llm_mode=r["llm_mode"],
                        section_count=int(r["section_count"]),
                        active_slot_count=int(r["active_slot_count"]),
                        unique_evidence_count=int(r["unique_evidence_count"]),
                        deliverable_sha256=r["deliverable_sha256"],
                    )
                )
                if len(matched) >= limit:
                    break
        return matched

    def export_run_bundle(
        self,
        run_id: str,
        *,
        output_path: Path | str | None = None,
        specs_by_id: Mapping[str, SubjectMapSpec] | None = None,
    ) -> AuditBundleSnapshot:
        """
        Reconstruct a portable `SHA-256`-attested `AuditBundleSnapshot` for `run_id`
        and optionally write it as UTF-8 JSON to `output_path`.
        """
        from fincrime_research.validation.audit_bundle import (
            build_audit_bundle_from_spine,
            export_audit_bundle_json,
        )

        bundle = build_audit_bundle_from_spine(self, run_id, specs_by_id=specs_by_id)
        if output_path is not None:
            export_audit_bundle_json(bundle, output_path)
        return bundle
