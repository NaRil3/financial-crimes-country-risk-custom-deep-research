"""
Standalone Zero-Database Offline Audit Bundle & Portfolio Benchmark Verifier (`UD-034`, M20).

Enables downstream compliance officers, Model Risk Management (MRM) reviewers, and CI gates to
independently verify any portable `fincrime_audit_bundle.v1` or `fincrime_portfolio_benchmark.v1`
JSON artifact (plus optional companion Markdown deliverable) with ZERO SQLite databases:
  - `CHECK_1_PAYLOAD_SHA256`: Schema version & canonical sorted-key `payload_sha256` verification.
  - `CHECK_2_DELIVERABLE_SHA256`: Optional companion `.md` UTF-8 `SHA-256` match against
    `header.deliverable_sha256`.
  - `CHECK_3_EVIDENCE_CLOSURE`: Referential closure between `atomic_claims` (`RESOLVED`,
    `PROVEN_ABSENCE`, `CONTESTED`, `UNPUBLISHED_GAP`) and `master_evidence_rows` (`Table B`).
  - `CHECK_4_NUMERIC_AND_GATE_INVARIANT`: Independent Gate-B `C-03` multi-digit numeric token
    grounding against `verbatim_span` / `doc_date` on `validated_claim` citations (catches
    numeric hallucinations even in re-signed JSON bundles) and non-empty verbatim anchor checks.
  - `CHECK_5_GRAPH_AND_ROLLUP_CLOSURE`: `Table 0` `rollup_rows` arithmetic closure against
    `atomic_claims` and `InferenceNode` (`INF-*`) multi-source `cites_upstream` graph closure.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from fincrime_research.validation.audit_bundle import (
    AUDIT_BUNDLE_SCHEMA_VERSION,
    compute_bundle_payload_sha256,
    parse_evidence_ids_display,
)
from fincrime_research.validation.gates import _extract_numeric_tokens, normalize_whitespace
from fincrime_research.validation.portfolio_benchmark import (
    PORTFOLIO_BENCHMARK_SCHEMA_VERSION,
    compute_portfolio_benchmark_sha256,
)

VERIFICATION_REPORT_SCHEMA_VERSION = "fincrime_verification_report.v1"

_CONTESTED_PREFIX_RE = re.compile(r"^\[(?P<ev>EV-[A-Za-z0-9_.:-]+)\]\s*(?P<body>.+)$", re.DOTALL)
_WEB_DELTA_NOTE_RE = re.compile(r"\s*\[WEB_DELTA_REQUIRED:[^\]]*\]")


@dataclass(frozen=True)
class VerificationControlResult:
    """Outcome of a single deterministic MRM verification control (`Table V1`)."""

    check_id: str
    control_name: str
    status: str  # PASS | FAIL | SKIPPED
    checked_items: int
    violation_count: int
    detail: str


@dataclass(frozen=True)
class VerificationViolation:
    """Granular audit finding when a verification control fails (`Table V2`)."""

    check_id: str
    location: str
    detail: str


@dataclass(frozen=True)
class BundleVerificationReport:
    """
    Prose-free interlocked Markdown & JSON Verification Certificate for one or more bundles.
    """

    target_path: str
    markdown_path: str | None
    detected_schema: str
    run_or_title: str
    jurisdiction_summary: str
    verified_at: str
    overall_passed: bool
    controls: tuple[VerificationControlResult, ...]
    violations: tuple[VerificationViolation, ...]

    def to_markdown(self) -> str:
        """Render prose-free interlocked Markdown Verification Certificate (`Table V0`–`V2`)."""
        verdict_badge = "VERIFIED_PASS" if self.overall_passed else "VERIFICATION_FAILED"
        md_lbl = f"`{self.markdown_path}`" if self.markdown_path else "`NONE (JSON-only)`"
        lines = [
            f"# Offline Audit Verification Certificate — `{verdict_badge}`",
            "",
            "## Table V0: Artifact & Attestation Header",
            "| Attribute | Verified Value |",
            "| :--- | :--- |",
            f"| Target JSON Artifact | `{self.target_path}` |",
            f"| Companion Markdown | {md_lbl} |",
            f"| Detected Schema | `{self.detected_schema}` |",
            f"| Run ID / Title | `{self.run_or_title}` |",
            f"| Jurisdiction Scope | `{self.jurisdiction_summary}` |",
            f"| Verified Timestamp (UTC) | `{self.verified_at}` |",
            f"| Overall Verdict | **`{verdict_badge}`** (`{len(self.violations)}` violation(s)) |",
            "",
            "## Table V1: Deterministic MRM Control Check Matrix",
            "| Check ID | Control Name | Status | Checked Items | Violations | Audit Detail |",
            "| :--- | :--- | :---: | :---: | :---: | :--- |",
        ]

        for c in self.controls:
            det_esc = c.detail.replace("|", "\\|")
            lines.append(
                f"| `{c.check_id}` | {c.control_name} | `{c.status}` | "
                f"`{c.checked_items}` | `{c.violation_count}` | {det_esc} |"
            )

        if self.violations:
            lines.extend(
                [
                    "",
                    "## Table V2: Verification Violations & Tamper Findings",
                    "| Check ID | Artifact Location | Violation Detail |",
                    "| :--- | :--- | :--- |",
                ]
            )
            for v in self.violations:
                loc_esc = v.location.replace("|", "\\|")
                vdet_esc = v.detail.replace("|", "\\|")
                lines.append(f"| `{v.check_id}` | `{loc_esc}` | {vdet_esc} |")

        return "\n".join(lines) + "\n"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": VERIFICATION_REPORT_SCHEMA_VERSION,
            "target_path": self.target_path,
            "markdown_path": self.markdown_path,
            "detected_schema": self.detected_schema,
            "run_or_title": self.run_or_title,
            "jurisdiction_summary": self.jurisdiction_summary,
            "verified_at": self.verified_at,
            "overall_passed": self.overall_passed,
            "verdict": "VERIFIED_PASS" if self.overall_passed else "VERIFICATION_FAILED",
            "violation_count": len(self.violations),
            "controls": [
                {
                    "check_id": c.check_id,
                    "control_name": c.control_name,
                    "status": c.status,
                    "checked_items": c.checked_items,
                    "violation_count": c.violation_count,
                    "detail": c.detail,
                }
                for c in self.controls
            ],
            "violations": [
                {
                    "check_id": v.check_id,
                    "location": v.location,
                    "detail": v.detail,
                }
                for v in self.violations
            ],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False) + "\n"


def _verify_audit_bundle_payload(
    payload: Mapping[str, Any],
    *,
    target_label: str,
    markdown_path: Path | None,
    verified_at: str,
) -> BundleVerificationReport:
    controls: list[VerificationControlResult] = []
    violations: list[VerificationViolation] = []

    hdr = payload.get("header") if isinstance(payload.get("header"), Mapping) else {}
    run_id = str(hdr.get("run_id") or "UNKNOWN_RUN")
    jur_lbl = str(hdr.get("jurisdiction_label") or "UNKNOWN_JURISDICTION")

    # CHECK 1: Canonical payload_sha256
    rec_sha = payload.get("payload_sha256")
    exp_sha = compute_bundle_payload_sha256(payload)
    if isinstance(rec_sha, str) and len(rec_sha) == 64 and hmac.compare_digest(rec_sha, exp_sha):
        controls.append(
            VerificationControlResult(
                check_id="CHECK_1_PAYLOAD_SHA256",
                control_name="Canonical JSON Payload SHA-256 Attestation",
                status="PASS",
                checked_items=1,
                violation_count=0,
                detail=f"Matched canonical digest {rec_sha[:16]}...",
            )
        )
    else:
        msg = f"payload_sha256 mismatch (recorded={str(rec_sha)[:16]}..., computed={exp_sha[:16]}...)"
        violations.append(VerificationViolation("CHECK_1_PAYLOAD_SHA256", "payload_sha256", msg))
        controls.append(
            VerificationControlResult(
                check_id="CHECK_1_PAYLOAD_SHA256",
                control_name="Canonical JSON Payload SHA-256 Attestation",
                status="FAIL",
                checked_items=1,
                violation_count=1,
                detail=msg,
            )
        )

    # CHECK 2: Companion Markdown deliverable_sha256
    if markdown_path is not None:
        deliv_rec_sha = str(hdr.get("deliverable_sha256") or "")
        md_sha = hashlib.sha256(markdown_path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
        if len(deliv_rec_sha) == 64 and hmac.compare_digest(deliv_rec_sha, md_sha):
            controls.append(
                VerificationControlResult(
                    check_id="CHECK_2_DELIVERABLE_SHA256",
                    control_name="Companion Markdown Deliverable SHA-256 Match",
                    status="PASS",
                    checked_items=1,
                    violation_count=0,
                    detail=f"Markdown SHA-256 matched header.deliverable_sha256 ({md_sha[:16]}...)",
                )
            )
        else:
            msg = (
                f"Markdown SHA-256 ({md_sha[:16]}...) does not match "
                f"header.deliverable_sha256 ({deliv_rec_sha[:16]}...)"
            )
            violations.append(
                VerificationViolation("CHECK_2_DELIVERABLE_SHA256", markdown_path.name, msg)
            )
            controls.append(
                VerificationControlResult(
                    check_id="CHECK_2_DELIVERABLE_SHA256",
                    control_name="Companion Markdown Deliverable SHA-256 Match",
                    status="FAIL",
                    checked_items=1,
                    violation_count=1,
                    detail=msg,
                )
            )
    else:
        controls.append(
            VerificationControlResult(
                check_id="CHECK_2_DELIVERABLE_SHA256",
                control_name="Companion Markdown Deliverable SHA-256 Match",
                status="SKIPPED",
                checked_items=0,
                violation_count=0,
                detail="No --markdown companion supplied; JSON bundle verified standalone",
            )
        )

    # CHECK 3: Referential Evidence Closure
    raw_evs = payload.get("master_evidence_rows") or []
    raw_claims = payload.get("atomic_claims") or []
    ev_by_id: dict[str, Mapping[str, Any]] = {}
    c3_violations: list[VerificationViolation] = []

    for idx, ev in enumerate(raw_evs):
        eid = str(ev.get("evidence_id") or "")
        if not eid:
            c3_violations.append(
                VerificationViolation(
                    "CHECK_3_EVIDENCE_CLOSURE",
                    f"master_evidence_rows[{idx}]",
                    "Empty evidence_id in Master Table B",
                )
            )
        elif eid in ev_by_id:
            c3_violations.append(
                VerificationViolation(
                    "CHECK_3_EVIDENCE_CLOSURE",
                    f"master_evidence_rows[{eid}]",
                    f"Duplicate evidence_id {eid!r} in Master Table B",
                )
            )
        else:
            ev_by_id[eid] = ev

    hdr_ev_cnt = int(hdr.get("unique_evidence_count") or 0)
    if hdr_ev_cnt != len(raw_evs):
        c3_violations.append(
            VerificationViolation(
                "CHECK_3_EVIDENCE_CLOSURE",
                "header.unique_evidence_count",
                f"header.unique_evidence_count={hdr_ev_cnt} != len(master_evidence_rows)={len(raw_evs)}",
            )
        )

    for clm in raw_claims:
        sec_id = str(clm.get("section_id") or "")
        slot_id = str(clm.get("slot_id") or "")
        loc = f"{sec_id}::{slot_id}"
        verdict = str(clm.get("verdict") or "")
        disp = str(clm.get("evidence_ids_display") or "")
        parsed_cited, _ = parse_evidence_ids_display(disp)

        if "cited_evidence_ids" in clm:
            explicit_cited = tuple(str(x) for x in (clm.get("cited_evidence_ids") or []))
            if explicit_cited != parsed_cited:
                c3_violations.append(
                    VerificationViolation(
                        "CHECK_3_EVIDENCE_CLOSURE",
                        loc,
                        f"cited_evidence_ids {list(explicit_cited)} != display {list(parsed_cited)}",
                    )
                )

        if verdict == "UNPUBLISHED_GAP":
            if parsed_cited:
                c3_violations.append(
                    VerificationViolation(
                        "CHECK_3_EVIDENCE_CLOSURE",
                        loc,
                        f"UNPUBLISHED_GAP claim must not cite evidence IDs (found {list(parsed_cited)})",
                    )
                )
        elif verdict in ("RESOLVED", "PROVEN_ABSENCE", "CONTESTED"):
            min_req = 2 if verdict == "CONTESTED" else 1
            if len(parsed_cited) < min_req:
                c3_violations.append(
                    VerificationViolation(
                        "CHECK_3_EVIDENCE_CLOSURE",
                        loc,
                        f"Verdict {verdict} requires >={min_req} cited EV-* anchor(s), found {len(parsed_cited)}",
                    )
                )
            for eid in parsed_cited:
                if eid not in ev_by_id:
                    c3_violations.append(
                        VerificationViolation(
                            "CHECK_3_EVIDENCE_CLOSURE",
                            loc,
                            f"Cited evidence_id {eid!r} missing from master_evidence_rows",
                        )
                    )
        else:
            c3_violations.append(
                VerificationViolation(
                    "CHECK_3_EVIDENCE_CLOSURE",
                    loc,
                    f"Unknown slot verdict {verdict!r}",
                )
            )

    violations.extend(c3_violations)
    controls.append(
        VerificationControlResult(
            check_id="CHECK_3_EVIDENCE_CLOSURE",
            control_name="Claim-to-Evidence Referential Closure",
            status="PASS" if not c3_violations else "FAIL",
            checked_items=len(raw_claims) + len(raw_evs),
            violation_count=len(c3_violations),
            detail=(
                f"All {len(raw_claims)} claim(s) & {len(raw_evs)} unique EV-* anchor(s) closed cleanly"
                if not c3_violations
                else f"{len(c3_violations)} referential closure violation(s) detected"
            ),
        )
    )

    # CHECK 4: Independent Gate-B C-03 Numeric Grounding & Non-Empty Verbatim Anchor Audit
    c4_violations: list[VerificationViolation] = []
    c4_checked = 0

    for eid, ev in ev_by_id.items():
        c4_checked += 1
        if not normalize_whitespace(str(ev.get("verbatim_span") or "")):
            c4_violations.append(
                VerificationViolation(
                    "CHECK_4_NUMERIC_AND_GATE_INVARIANT",
                    f"master_evidence_rows[{eid}]",
                    "Empty verbatim_span in Evidence Audit Ledger",
                )
            )

    for clm in raw_claims:
        verdict = str(clm.get("verdict") or "")
        if verdict not in ("RESOLVED", "PROVEN_ABSENCE", "CONTESTED"):
            continue
        sec_id = str(clm.get("section_id") or "")
        slot_id = str(clm.get("slot_id") or "")
        loc = f"{sec_id}::{slot_id}"
        raw_fact = _WEB_DELTA_NOTE_RE.sub("", str(clm.get("validated_fact_claim") or "")).strip()
        cited, _ = parse_evidence_ids_display(str(clm.get("evidence_ids_display") or ""))
        if not cited:
            continue

        if verdict == "CONTESTED" and " | VS | " in raw_fact:
            segments: list[tuple[str, str]] = []
            for seg in raw_fact.split(" | VS | "):
                m = _CONTESTED_PREFIX_RE.match(seg.strip())
                if m:
                    segments.append((m.group("ev"), m.group("body")))
        else:
            segments = [(cited[0], raw_fact)]

        for seg_eid, seg_text in segments:
            ev = ev_by_id.get(seg_eid)
            if ev is None:
                continue
            gate_v = str(ev.get("gate_verdicts") or "")
            # Deterministic SQLite truth slots include multi-vintage trajectories compiled from SQLite
            if "D:ZERO_LLM_TRUTH" in gate_v:
                continue
            c4_checked += 1
            claim_nums = _extract_numeric_tokens(seg_text)
            grounded_nums = _extract_numeric_tokens(str(ev.get("verbatim_span") or ""))
            doc_dt = str(ev.get("doc_date") or "")
            if doc_dt and doc_dt != "N/A":
                grounded_nums |= _extract_numeric_tokens(doc_dt)
            ungrounded = sorted(claim_nums - grounded_nums)
            if ungrounded:
                c4_violations.append(
                    VerificationViolation(
                        "CHECK_4_NUMERIC_AND_GATE_INVARIANT",
                        loc,
                        f"Ungrounded C-03 numeric token(s) {ungrounded} in claim not present in {seg_eid} verbatim_span",
                    )
                )

    violations.extend(c4_violations)
    controls.append(
        VerificationControlResult(
            check_id="CHECK_4_NUMERIC_AND_GATE_INVARIANT",
            control_name="Gate-B C-03 Numeric Grounding & Verbatim Span Audit",
            status="PASS" if not c4_violations else "FAIL",
            checked_items=c4_checked,
            violation_count=len(c4_violations),
            detail=(
                f"Verified {c4_checked} verbatim anchor(s) and non-vault numeric claim grounding"
                if not c4_violations
                else f"{len(c4_violations)} numeric grounding / verbatim span violation(s) detected"
            ),
        )
    )

    # CHECK 5: Table 0 Rollup Arithmetic & InferenceNode Provenance Graph Closure
    c5_violations: list[VerificationViolation] = []
    rollups = payload.get("rollup_rows") or []
    inferences = payload.get("master_inference_nodes") or []
    edges = payload.get("master_provenance_edges") or []

    hdr_slots = int(hdr.get("active_slot_count") or 0)
    if hdr_slots != len(raw_claims):
        c5_violations.append(
            VerificationViolation(
                "CHECK_5_GRAPH_AND_ROLLUP_CLOSURE",
                "header.active_slot_count",
                f"header.active_slot_count={hdr_slots} != len(atomic_claims)={len(raw_claims)}",
            )
        )

    claims_by_sec: dict[str, list[Mapping[str, Any]]] = {}
    for clm in raw_claims:
        claims_by_sec.setdefault(str(clm.get("section_id") or ""), []).append(clm)

    for rr in rollups:
        sid = str(rr.get("section_id") or "")
        s_claims = claims_by_sec.get(sid, [])
        exp_act = len(s_claims)
        exp_res = sum(1 for c in s_claims if c.get("verdict") == "RESOLVED")
        exp_abs = sum(1 for c in s_claims if c.get("verdict") == "PROVEN_ABSENCE")
        exp_con = sum(1 for c in s_claims if c.get("verdict") == "CONTESTED")
        exp_gap = sum(1 for c in s_claims if c.get("verdict") == "UNPUBLISHED_GAP")
        if (
            int(rr.get("active_slots", -1)) != exp_act
            or int(rr.get("resolved_count", -1)) != exp_res
            or int(rr.get("proven_absence_count", -1)) != exp_abs
            or int(rr.get("contested_count", -1)) != exp_con
            or int(rr.get("unpublished_gap_count", -1)) != exp_gap
        ):
            c5_violations.append(
                VerificationViolation(
                    "CHECK_5_GRAPH_AND_ROLLUP_CLOSURE",
                    f"rollup_rows[{sid}]",
                    "Table 0 section verdict counts do not reconcile with atomic_claims",
                )
            )

    upstream_pairs = {
        (str(e.get("from_evidence_id")), str(e.get("to_evidence_id")))
        for e in edges
        if e.get("relation") == "cites_upstream"
    }
    for inf in inferences:
        inf_id = str(inf.get("inference_id") or "")
        in_evs = [str(x) for x in (inf.get("input_evidence_ids") or [])]
        if len(in_evs) < 2:
            c5_violations.append(
                VerificationViolation(
                    "CHECK_5_GRAPH_AND_ROLLUP_CLOSURE",
                    f"master_inference_nodes[{inf_id}]",
                    f"InferenceNode must cite >=2 input_evidence_ids (found {len(in_evs)})",
                )
            )
        for eid in in_evs:
            if eid not in ev_by_id:
                c5_violations.append(
                    VerificationViolation(
                        "CHECK_5_GRAPH_AND_ROLLUP_CLOSURE",
                        f"master_inference_nodes[{inf_id}]",
                        f"InferenceNode input {eid!r} missing from master_evidence_rows",
                    )
                )
            if edges and (inf_id, eid) not in upstream_pairs:
                c5_violations.append(
                    VerificationViolation(
                        "CHECK_5_GRAPH_AND_ROLLUP_CLOSURE",
                        f"master_inference_nodes[{inf_id}]",
                        f"Missing cites_upstream edge ({inf_id} -> {eid}) in master_provenance_edges",
                    )
                )

    violations.extend(c5_violations)
    controls.append(
        VerificationControlResult(
            check_id="CHECK_5_GRAPH_AND_ROLLUP_CLOSURE",
            control_name="Table 0 Rollup Arithmetic & InferenceNode Graph Closure",
            status="PASS" if not c5_violations else "FAIL",
            checked_items=len(rollups) + len(inferences) + 1,
            violation_count=len(c5_violations),
            detail=(
                f"Reconciled {len(rollups)} section rollup(s) & {len(inferences)} InferenceNode(s)"
                if not c5_violations
                else f"{len(c5_violations)} rollup/graph closure violation(s) detected"
            ),
        )
    )

    return BundleVerificationReport(
        target_path=target_label,
        markdown_path=markdown_path.name if markdown_path is not None else None,
        detected_schema=AUDIT_BUNDLE_SCHEMA_VERSION,
        run_or_title=run_id,
        jurisdiction_summary=jur_lbl,
        verified_at=verified_at,
        overall_passed=(len(violations) == 0),
        controls=tuple(controls),
        violations=tuple(violations),
    )


def _verify_portfolio_benchmark_payload(
    payload: Mapping[str, Any],
    *,
    target_label: str,
    verified_at: str,
) -> BundleVerificationReport:
    controls: list[VerificationControlResult] = []
    violations: list[VerificationViolation] = []

    title = str(payload.get("benchmark_title") or "UNKNOWN_BENCHMARK")
    profiles = payload.get("profiles") or []
    isos = ", ".join(str(p.get("jurisdiction_iso") or "?") for p in profiles)

    rec_sha = payload.get("payload_sha256")
    exp_sha = compute_portfolio_benchmark_sha256(payload)
    if isinstance(rec_sha, str) and len(rec_sha) == 64 and hmac.compare_digest(rec_sha, exp_sha):
        controls.append(
            VerificationControlResult(
                check_id="CHECK_1_PAYLOAD_SHA256",
                control_name="Canonical JSON Payload SHA-256 Attestation",
                status="PASS",
                checked_items=1,
                violation_count=0,
                detail=f"Matched canonical benchmark digest {rec_sha[:16]}...",
            )
        )
    else:
        msg = f"payload_sha256 mismatch (recorded={str(rec_sha)[:16]}..., computed={exp_sha[:16]}...)"
        violations.append(VerificationViolation("CHECK_1_PAYLOAD_SHA256", "payload_sha256", msg))
        controls.append(
            VerificationControlResult(
                check_id="CHECK_1_PAYLOAD_SHA256",
                control_name="Canonical JSON Payload SHA-256 Attestation",
                status="FAIL",
                checked_items=1,
                violation_count=1,
                detail=msg,
            )
        )

    c_struct: list[VerificationViolation] = []
    jur_cnt = int(payload.get("jurisdiction_count") or 0)
    if jur_cnt != len(profiles) or len(profiles) < 2:
        c_struct.append(
            VerificationViolation(
                "CHECK_2_BENCHMARK_INVARIANT",
                "jurisdiction_count",
                f"Expected >=2 profiles matching jurisdiction_count={jur_cnt}, got {len(profiles)}",
            )
        )

    ranks = [int(p.get("rank") or 0) for p in profiles]
    if ranks != list(range(1, len(profiles) + 1)):
        c_struct.append(
            VerificationViolation(
                "CHECK_2_BENCHMARK_INVARIANT",
                "profiles.rank",
                f"Profile ranks must be contiguous 1..{len(profiles)} (got {ranks})",
            )
        )

    idx_checked = 0
    for p in profiles:
        iso = str(p.get("jurisdiction_iso") or "?")
        sc = p.get("slot_counts") or {}
        tot = (
            int(sc.get("resolved", 0))
            + int(sc.get("proven_absence", 0))
            + int(sc.get("contested", 0))
            + int(sc.get("unpublished_gap", 0))
        )
        if tot != int(sc.get("active", -1)):
            c_struct.append(
                VerificationViolation(
                    "CHECK_2_BENCHMARK_INVARIANT",
                    f"profiles[{iso}].slot_counts",
                    "Profile slot_counts sum does not equal active slot count",
                )
            )
        for ic in p.get("normalized_indices") or []:
            idx_checked += 1
            norm_val = float(ic.get("normalized_risk_0_100", -1.0))
            if not (0.0 <= norm_val <= 100.0):
                c_struct.append(
                    VerificationViolation(
                        "CHECK_2_BENCHMARK_INVARIANT",
                        f"profiles[{iso}].normalized_indices",
                        f"normalized_risk_0_100={norm_val} out of [0.0, 100.0] bounds",
                    )
                )

    violations.extend(c_struct)
    controls.append(
        VerificationControlResult(
            check_id="CHECK_2_BENCHMARK_INVARIANT",
            control_name="Portfolio Rank, Slot Closure & [0, 100] Risk Scale Audit",
            status="PASS" if not c_struct else "FAIL",
            checked_items=len(profiles) + idx_checked,
            violation_count=len(c_struct),
            detail=(
                f"Verified {len(profiles)} ranked profiles and {idx_checked} normalized index cell(s)"
                if not c_struct
                else f"{len(c_struct)} benchmark invariant violation(s) detected"
            ),
        )
    )

    return BundleVerificationReport(
        target_path=target_label,
        markdown_path=None,
        detected_schema=PORTFOLIO_BENCHMARK_SCHEMA_VERSION,
        run_or_title=title,
        jurisdiction_summary=isos,
        verified_at=verified_at,
        overall_passed=(len(violations) == 0),
        controls=tuple(controls),
        violations=tuple(violations),
    )


def verify_json_artifact_dict(
    payload: Mapping[str, Any],
    *,
    target_label: str = "<in-memory>",
    markdown_path: Path | str | None = None,
    verified_at: str | None = None,
) -> BundleVerificationReport:
    """
    Independently audit a parsed `fincrime_audit_bundle.v1` or `fincrime_portfolio_benchmark.v1`
    JSON object and return a structured `BundleVerificationReport`.
    """
    ts = verified_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    md_p = Path(markdown_path) if markdown_path else None
    schema_ver = str(payload.get("schema_version") or "MISSING_SCHEMA_VERSION")

    if schema_ver == AUDIT_BUNDLE_SCHEMA_VERSION:
        return _verify_audit_bundle_payload(
            payload,
            target_label=target_label,
            markdown_path=md_p,
            verified_at=ts,
        )
    if schema_ver == PORTFOLIO_BENCHMARK_SCHEMA_VERSION:
        return _verify_portfolio_benchmark_payload(
            payload,
            target_label=target_label,
            verified_at=ts,
        )

    v = VerificationViolation(
        "CHECK_0_SCHEMA_VERSION",
        "schema_version",
        f"Unsupported schema_version {schema_ver!r} (expected {AUDIT_BUNDLE_SCHEMA_VERSION!r} or {PORTFOLIO_BENCHMARK_SCHEMA_VERSION!r})",
    )
    ctrl = VerificationControlResult(
        check_id="CHECK_0_SCHEMA_VERSION",
        control_name="Artifact Schema Version Check",
        status="FAIL",
        checked_items=1,
        violation_count=1,
        detail=v.detail,
    )
    return BundleVerificationReport(
        target_path=target_label,
        markdown_path=md_p.name if md_p else None,
        detected_schema=schema_ver,
        run_or_title="UNSUPPORTED",
        jurisdiction_summary="N/A",
        verified_at=ts,
        overall_passed=False,
        controls=(ctrl,),
        violations=(v,),
    )


def verify_json_artifact_file(
    json_path: Path | str,
    *,
    markdown_path: Path | str | None = None,
    auto_pair_markdown: bool = False,
) -> BundleVerificationReport:
    """
    Verify a JSON Audit Bundle or Portfolio Benchmark file on disk.

    When `auto_pair_markdown=True` and `markdown_path` is omitted, automatically pairs
    `*_bundle.json` with a sibling `*_dossier.md` if present on disk.
    """
    jp = Path(json_path)
    resolved_md: Path | None = Path(markdown_path) if markdown_path else None
    if resolved_md is None and auto_pair_markdown and jp.name.endswith("_bundle.json"):
        candidate_md = jp.with_name(jp.name.replace("_bundle.json", "_dossier.md"))
        if candidate_md.is_file():
            resolved_md = candidate_md

    raw = json.loads(jp.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError(f"Artifact {jp} root must be a JSON object.")

    return verify_json_artifact_dict(
        raw,
        target_label=jp.name,
        markdown_path=resolved_md,
    )


def verify_artifact_batch(
    json_paths: Sequence[Path | str],
    *,
    auto_pair_markdown: bool = True,
) -> tuple[bool, tuple[BundleVerificationReport, ...]]:
    """Verify multiple JSON artifacts in one pass, returning `(all_passed, reports)`."""
    reports = tuple(
        verify_json_artifact_file(p, auto_pair_markdown=auto_pair_markdown) for p in json_paths
    )
    all_ok = all(r.overall_passed for r in reports)
    return all_ok, reports
