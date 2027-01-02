"""
Deterministic Multi-Country Portfolio Risk Benchmarking Engine (`UD-032`, Milestone M18).

Compares a basket of 2+ Country Risk Dossiers (`AuditBundleSnapshot`s loaded from live runs,
persisted `AuditSpineStore` runs, or portable JSON Audit Bundles) across the 10-section
FinCEN AML/CFT National Priorities taxonomy and compiles prose-free interlocked Markdown
matrices (`UD-001`, `UD-002`) plus a `SHA-256`-attested `fincrime_portfolio_benchmark.v1` JSON:
  - `Table Π0: Executive Cross-Jurisdiction Posture & Coverage Matrix`
  - `Table ΠA: Sovereign & Multilateral Sanctions / Special Measures Matrix`
  - `Table ΠB: Polarity-Normalized Cross-Index Risk & Governance Matrix (0–100, Higher=Higher Risk)`
  - `Table ΠC: 10-Section Coverage & Contradiction Matrix`
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from fincrime_research.models import SlotVerdict
from fincrime_research.validation.audit_bundle import (
    AuditBundleSnapshot,
    build_audit_bundle_from_spine,
    parse_evidence_ids_display,
)
from fincrime_research.validation.audit_spine import AuditSpineStore
from fincrime_research.vault.indices_store import DEFAULT_INDEX_DEFINITIONS

if TYPE_CHECKING:
    from fincrime_research.specs.subject_map import SubjectMapSpec

PORTFOLIO_BENCHMARK_SCHEMA_VERSION = "fincrime_portfolio_benchmark.v1"

SANCTIONS_AUTHORITY_COLUMNS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("UN-SANCTIONS", "UNSC Consolidated", ("un_sanction", "unsc", "un_1267", "un_1718", "un_2231")),
    ("US-OFAC", "US OFAC", ("ofac",)),
    ("US-FINCEN-ADV", "US FinCEN Adv / 311", ("fincen_adv", "fincen_311", "fincen_alert", "special_measure", "fincen_")),
    ("EU-SANCTIONS", "EU Sanctions", ("eu_sanction",)),
    ("UK-OFSI", "UK Sanctions (UKSL)", ("uk_ofsi", "uk_sanction", "uksl")),
)

_ISO_PARENS_RE = re.compile(r"\(([A-Z]{2,3}(?:-[A-Z0-9]{1,3})?)\)\s*$")
_FATF_RATING_RE = re.compile(r"\bRated\s+(NC|PC|LC|C|LE|ME|SE|HE)\s+on\s+(R\.\d+|IO\.\d+)\b")
_FATF_TRUTH_SPAN_RE = re.compile(r"^(R\.\d+|IO\.\d+):\s*(NC|PC|LC|C|LE|ME|SE|HE)\b")
_GREY_EXIT_DATE_RE = re.compile(r"\bexited\b[^.]*?\bon\s+(20\d{2}-\d{2}-\d{2})\b", re.IGNORECASE)

_INDEX_SCORE_RE = re.compile(
    r"^(?P<label>.+?)\s+score:\s+(?P<val>-?\d+(?:\.\d+)?)\s*/\s*(?P<scale>-?\d+(?:\.\d+)?)\s*"
    r"\((?P<vintage>\d{4})\s+vintage,\s*(?P<polarity>HIGHER_IS_HIGHER_RISK|HIGHER_IS_LOWER_RISK)\)",
    re.IGNORECASE,
)

_ACTIVE_COUNT_RE = re.compile(
    r"\b(\d+)\s+active\s+(?:[A-Za-z0-9_/-]+\s+)?"
    r"(?:designations?|sanctions?\s+regimes?|entries|targets|individuals|entities)\b",
    re.IGNORECASE,
)
_ZERO_ACTIVE_RE = re.compile(
    r"\b(?:0\s+active\s+|no\s+active\s+|zero\s+active\s+)",
    re.IGNORECASE,
)

_INDEX_BOUNDS_BY_ID: dict[str, tuple[float, float]] = {
    defn.index_id: (defn.scale_min, defn.scale_max) for defn in DEFAULT_INDEX_DEFINITIONS
}


def compute_portfolio_benchmark_sha256(payload_without_digest: Mapping[str, Any]) -> str:
    """Compute canonical UTF-8 JSON `SHA-256` digest over all fields except `payload_sha256`."""
    canonical_obj = {k: v for k, v in payload_without_digest.items() if k != "payload_sha256"}
    canonical_bytes = json.dumps(
        canonical_obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical_bytes).hexdigest()


def verify_portfolio_benchmark_dict(payload: Mapping[str, Any], *, strict: bool = False) -> bool:
    """Verify schema version and `payload_sha256` integrity of a Portfolio Benchmark JSON object."""
    schema_ver = payload.get("schema_version")
    if schema_ver != PORTFOLIO_BENCHMARK_SCHEMA_VERSION:
        if strict:
            raise ValueError(
                f"Unsupported portfolio benchmark schema_version: {schema_ver!r} "
                f"(expected {PORTFOLIO_BENCHMARK_SCHEMA_VERSION!r})."
            )
        return False

    recorded = payload.get("payload_sha256")
    if not isinstance(recorded, str) or len(recorded) != 64:
        if strict:
            raise ValueError("Missing or malformed 64-char hex 'payload_sha256' in benchmark JSON.")
        return False

    expected = compute_portfolio_benchmark_sha256(payload)
    matched = hmac.compare_digest(recorded, expected)
    if not matched and strict:
        raise ValueError(
            f"Portfolio benchmark payload_sha256 mismatch (recorded={recorded[:12]}..., "
            f"computed={expected[:12]}...): benchmark payload was modified."
        )
    return matched


def normalize_index_score_to_risk_0_100(
    *,
    numeric_value: float,
    scale_min: float,
    scale_max: float,
    polarity: str,
) -> float:
    """
    Map an index observation onto a unified `0.0–100.0` risk scale (`100.0 = maximum risk`).

    - `HIGHER_IS_HIGHER_RISK` (e.g., `GITOC-OCI` `1..10`, `BASEL-AML` `0..10`):
      `((clamped - scale_min) / (scale_max - scale_min)) * 100`
    - `HIGHER_IS_LOWER_RISK` (e.g., `WB-WGI` `-2.5..+2.5`, `TI-CPI` `0..100`, GI-TOC Resilience):
      `((scale_max - clamped) / (scale_max - scale_min)) * 100`
    """
    span = scale_max - scale_min
    if span <= 0.0:
        raise ValueError(f"Invalid index scale bounds [{scale_min}, {scale_max}].")
    clamped = min(max(numeric_value, scale_min), scale_max)
    pol = polarity.strip().upper()
    if pol == "HIGHER_IS_HIGHER_RISK":
        raw_pct = ((clamped - scale_min) / span) * 100.0
    elif pol == "HIGHER_IS_LOWER_RISK":
        raw_pct = ((scale_max - clamped) / span) * 100.0
    else:
        raise ValueError(f"Unsupported index risk polarity: {polarity!r}.")
    return round(raw_pct, 2)


@dataclass(frozen=True)
class SanctionsAuthorityCell:
    """Per-authority sanctions/advisory status cell inside `Table ΠA`."""

    authority_source_id: str
    status: str  # ACTIVE | PROVEN_ABSENCE | NONE_RESOLVED
    detail_badge: str
    evidence_id: str | None


@dataclass(frozen=True)
class NormalizedIndexCell:
    """Polarity-normalized `[0, 100]` index observation cell inside `Table ΠB`."""

    indicator_key: str
    index_id: str
    indicator_label: str
    raw_value: float
    scale_min: float
    scale_max: float
    vintage_year: int
    polarity: str
    normalized_risk_0_100: float
    evidence_id: str


@dataclass(frozen=True)
class JurisdictionPortfolioProfile:
    """Aggregated structural risk & evidentiary coverage profile for one benchmarked country."""

    rank: int
    jurisdiction_iso: str
    jurisdiction_label: str
    run_id: str
    min_pub_date: str | None
    deliverable_sha256: str
    fatf_monitoring_status: str
    fatf_monitoring_severity: int
    fatf_monitoring_display: str
    fatf_monitoring_evidence_id: str | None
    fatf_technical_total: int
    fatf_nc_metrics: tuple[str, ...]
    fatf_pc_metrics: tuple[str, ...]
    fatf_effectiveness_total: int
    fatf_le_metrics: tuple[str, ...]
    fatf_me_metrics: tuple[str, ...]
    mean_normalized_index_risk: float | None
    active_sanctions_authority_count: int
    sanctions_by_authority: Mapping[str, SanctionsAuthorityCell]
    index_cells_by_key: Mapping[str, NormalizedIndexCell]
    active_slots: int
    resolved_slots: int
    proven_absence_slots: int
    contested_slots: int
    unpublished_gap_slots: int
    unique_evidence_count: int
    section_coverage_by_id: Mapping[str, tuple[int, int, int]]  # (resolved+absence, active, contested)

    @property
    def fatf_technical_bottleneck_count(self) -> int:
        return len(self.fatf_nc_metrics) + len(self.fatf_pc_metrics)

    @property
    def fatf_effectiveness_bottleneck_count(self) -> int:
        return len(self.fatf_le_metrics) + len(self.fatf_me_metrics)


@dataclass(frozen=True)
class PortfolioBenchmarkDeliverable:
    """
    Multi-country comparative risk matrix deliverable (`Table Π0`–`Table ΠC` + `SHA-256` JSON).
    """

    schema_version: str
    benchmark_title: str
    generated_at: str
    profiles: tuple[JurisdictionPortfolioProfile, ...]
    indicator_catalog: tuple[tuple[str, str, str], ...]  # (indicator_key, index_id, indicator_label)
    section_catalog: tuple[tuple[str, str], ...]  # (section_id, section_title)
    payload_sha256: str

    def _format_tech_bottlenecks(self, p: JurisdictionPortfolioProfile) -> str:
        if p.fatf_technical_total == 0:
            return "`N/A`"
        cnt = p.fatf_technical_bottleneck_count
        if cnt == 0:
            return f"`0/{p.fatf_technical_total}` *(all LC/C)*"
        parts: list[str] = []
        if p.fatf_nc_metrics:
            parts.append("NC: " + ",".join(p.fatf_nc_metrics[:4]))
        if p.fatf_pc_metrics:
            parts.append("PC: " + ",".join(p.fatf_pc_metrics[:4]))
        suffix = "; ".join(parts)
        return f"`{cnt}/{p.fatf_technical_total}` ({suffix})"

    def _format_eff_bottlenecks(self, p: JurisdictionPortfolioProfile) -> str:
        if p.fatf_effectiveness_total == 0:
            return "`N/A`"
        cnt = p.fatf_effectiveness_bottleneck_count
        if cnt == 0:
            return f"`0/{p.fatf_effectiveness_total}` *(all SE/HE)*"
        parts: list[str] = []
        if p.fatf_le_metrics:
            parts.append("LE: " + ",".join(p.fatf_le_metrics[:4]))
        if p.fatf_me_metrics:
            parts.append("ME: " + ",".join(p.fatf_me_metrics[:4]))
        suffix = "; ".join(parts)
        return f"`{cnt}/{p.fatf_effectiveness_total}` ({suffix})"

    def to_markdown(self) -> str:
        """Render prose-free interlocked multi-country comparative Markdown matrices (`Table Π0`–`ΠC`)."""
        isos_disp = ", ".join(f"`{p.jurisdiction_iso}`" for p in self.profiles)
        lines = [
            f"# {self.benchmark_title}",
            "",
            (
                f"*Generated: `{self.generated_at}` · Benchmarked Jurisdictions (`{len(self.profiles)}`): "
                f"{isos_disp} · Payload SHA-256: `{self.payload_sha256[:16]}...`*"
            ),
            "",
            "## Table Π0: Executive Cross-Jurisdiction Posture & Coverage Matrix",
            (
                "| Rank | Jurisdiction | FATF Plenary Posture (`S2.01`) | FATF Technical (`NC/PC`) | "
                "FATF Effectiveness (`LE/ME`) | Mean Index Risk (`0–100`) | Sanctions / Nexus Authorities | "
                "Verdicts (`RES/ABS/CONT/GAP`) | Unique EVs | Run / Digest |"
            ),
            "| :---: | :--- | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :--- |",
        ]

        for p in self.profiles:
            idx_disp = (
                f"`{p.mean_normalized_index_risk:.1f} / 100`"
                if p.mean_normalized_index_risk is not None
                else "`N/A`"
            )
            mon_ev = f" (`{p.fatf_monitoring_evidence_id}`)" if p.fatf_monitoring_evidence_id else ""
            verdict_disp = (
                f"`{p.resolved_slots}/{p.proven_absence_slots}/"
                f"{p.contested_slots}/{p.unpublished_gap_slots}`"
            )
            lines.append(
                f"| `#{p.rank}` | **{p.jurisdiction_label}** | `{p.fatf_monitoring_display}`{mon_ev} | "
                f"{self._format_tech_bottlenecks(p)} | {self._format_eff_bottlenecks(p)} | "
                f"{idx_disp} | `{p.active_sanctions_authority_count} / {len(SANCTIONS_AUTHORITY_COLUMNS)}` | "
                f"{verdict_disp} | `{p.unique_evidence_count}` | "
                f"`{p.run_id}` (`{p.deliverable_sha256[:8]}`) |"
            )

        # Table ΠA: Sanctions & Special Measures Matrix
        auth_headers = " | ".join(lbl for _, lbl, _ in SANCTIONS_AUTHORITY_COLUMNS)
        auth_align = " | ".join(":---" for _ in SANCTIONS_AUTHORITY_COLUMNS)
        lines.extend(
            [
                "",
                "## Table ΠA: Sovereign & Multilateral Sanctions / Special Measures Matrix",
                f"| Jurisdiction | FATF Plenary (`S2.01`) | {auth_headers} |",
                f"| :--- | :--- | {auth_align} |",
            ]
        )
        for p in self.profiles:
            cells: list[str] = []
            for src_id, _, _ in SANCTIONS_AUTHORITY_COLUMNS:
                c = p.sanctions_by_authority[src_id]
                if c.status == "ACTIVE":
                    ev_s = f" · `{c.evidence_id}`" if c.evidence_id else ""
                    cells.append(f"`{c.detail_badge}`{ev_s}")
                elif c.status == "PROVEN_ABSENCE":
                    ev_s = f" · `{c.evidence_id}`" if c.evidence_id else ""
                    cells.append(f"`PROVEN_ABSENCE`{ev_s}")
                else:
                    cells.append("`NONE_RESOLVED`")
            lines.append(
                f"| **{p.jurisdiction_label}** | `{p.fatf_monitoring_display}` | "
                + " | ".join(cells)
                + " |"
            )

        # Table ΠB: Polarity-Normalized Cross-Index Risk Matrix
        if self.indicator_catalog:
            jur_cols = " | ".join(f"**{p.jurisdiction_iso}** (`Risk 0–100` / Raw)" for p in self.profiles)
            jur_align = " | ".join(":---" for _ in self.profiles)
            lines.extend(
                [
                    "",
                    "## Table ΠB: Polarity-Normalized Cross-Index Risk Matrix (`100.0 = Maximum Risk`)",
                    f"| Index Source | Indicator | {jur_cols} |",
                    f"| :--- | :--- | {jur_align} |",
                ]
            )
            for ind_key, idx_id, ind_lbl in self.indicator_catalog:
                row_cells: list[str] = []
                for p in self.profiles:
                    ic = p.index_cells_by_key.get(ind_key)
                    if ic is None:
                        row_cells.append("`—`")
                    else:
                        row_cells.append(
                            f"`{ic.normalized_risk_0_100:.1f}` "
                            f"(raw `{ic.raw_value:.2f}/{ic.scale_max:g}`, `{ic.vintage_year}`, `{ic.evidence_id}`)"
                        )
                lbl_esc = ind_lbl.replace("|", "\\|")
                lines.append(f"| `{idx_id}` | {lbl_esc} | " + " | ".join(row_cells) + " |")

        # Table ΠC: Section-by-Section Coverage & Contradiction Matrix
        if self.section_catalog:
            sec_jur_cols = " | ".join(f"**{p.jurisdiction_iso}** (`Resolved/Slots`)" for p in self.profiles)
            sec_jur_align = " | ".join(":---:" for _ in self.profiles)
            lines.extend(
                [
                    "",
                    "## Table ΠC: 10-Section Taxonomy Coverage & Contradiction Matrix",
                    f"| Section ID | Section Title | {sec_jur_cols} |",
                    f"| :--- | :--- | {sec_jur_align} |",
                ]
            )
            for sec_id, sec_title in self.section_catalog:
                scells: list[str] = []
                for p in self.profiles:
                    cov = p.section_coverage_by_id.get(sec_id)
                    if cov is None:
                        scells.append("`—`")
                    else:
                        res_abs, act, cont = cov
                        cont_flag = f" (`{cont} CONTESTED`)" if cont > 0 else ""
                        scells.append(f"`{res_abs}/{act}`{cont_flag}")
                t_esc = sec_title.replace("|", "\\|")
                lines.append(f"| `{sec_id}` | {t_esc} | " + " | ".join(scells) + " |")

        return "\n".join(lines) + "\n"

    def _unsigned_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "benchmark_title": self.benchmark_title,
            "generated_at": self.generated_at,
            "jurisdiction_count": len(self.profiles),
            "indicator_catalog": [
                {"indicator_key": k, "index_id": idx, "indicator_label": lbl}
                for k, idx, lbl in self.indicator_catalog
            ],
            "section_catalog": [
                {"section_id": sid, "section_title": stitle}
                for sid, stitle in self.section_catalog
            ],
            "profiles": [
                {
                    "rank": p.rank,
                    "jurisdiction_iso": p.jurisdiction_iso,
                    "jurisdiction_label": p.jurisdiction_label,
                    "run_id": p.run_id,
                    "min_pub_date": p.min_pub_date,
                    "deliverable_sha256": p.deliverable_sha256,
                    "fatf_monitoring_status": p.fatf_monitoring_status,
                    "fatf_monitoring_severity": p.fatf_monitoring_severity,
                    "fatf_monitoring_display": p.fatf_monitoring_display,
                    "fatf_monitoring_evidence_id": p.fatf_monitoring_evidence_id,
                    "fatf_technical_total": p.fatf_technical_total,
                    "fatf_nc_metrics": list(p.fatf_nc_metrics),
                    "fatf_pc_metrics": list(p.fatf_pc_metrics),
                    "fatf_effectiveness_total": p.fatf_effectiveness_total,
                    "fatf_le_metrics": list(p.fatf_le_metrics),
                    "fatf_me_metrics": list(p.fatf_me_metrics),
                    "mean_normalized_index_risk": p.mean_normalized_index_risk,
                    "active_sanctions_authority_count": p.active_sanctions_authority_count,
                    "sanctions_by_authority": {
                        src_id: {
                            "status": cell.status,
                            "detail_badge": cell.detail_badge,
                            "evidence_id": cell.evidence_id,
                        }
                        for src_id, cell in p.sanctions_by_authority.items()
                    },
                    "normalized_indices": [
                        {
                            "indicator_key": ic.indicator_key,
                            "index_id": ic.index_id,
                            "indicator_label": ic.indicator_label,
                            "raw_value": ic.raw_value,
                            "scale_min": ic.scale_min,
                            "scale_max": ic.scale_max,
                            "vintage_year": ic.vintage_year,
                            "polarity": ic.polarity,
                            "normalized_risk_0_100": ic.normalized_risk_0_100,
                            "evidence_id": ic.evidence_id,
                        }
                        for ic in p.index_cells_by_key.values()
                    ],
                    "slot_counts": {
                        "active": p.active_slots,
                        "resolved": p.resolved_slots,
                        "proven_absence": p.proven_absence_slots,
                        "contested": p.contested_slots,
                        "unpublished_gap": p.unpublished_gap_slots,
                    },
                    "unique_evidence_count": p.unique_evidence_count,
                    "section_coverage": {
                        sid: {
                            "resolved_or_absence": cov[0],
                            "active_slots": cov[1],
                            "contested_slots": cov[2],
                        }
                        for sid, cov in p.section_coverage_by_id.items()
                    },
                }
                for p in self.profiles
            ],
        }

    def to_dict(self) -> dict[str, Any]:
        payload = self._unsigned_dict()
        payload["payload_sha256"] = self.payload_sha256
        return payload

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False) + "\n"

    def verify_integrity(self) -> bool:
        expected = compute_portfolio_benchmark_sha256(self._unsigned_dict())
        return hmac.compare_digest(self.payload_sha256, expected)


def _metric_sort_key(metric_id: str) -> tuple[int, int]:
    prefix, _, num_str = metric_id.partition(".")
    rank_grp = 0 if prefix == "R" else 1
    num = int(num_str) if num_str.isdigit() else 999
    return (rank_grp, num)


def _extract_iso_from_label(jurisdiction_label: str) -> str:
    m = _ISO_PARENS_RE.search(jurisdiction_label.strip())
    if m:
        return m.group(1).upper()
    return jurisdiction_label.strip().upper()[:6]


def _resolve_index_id_and_bounds(
    source_and_tier: str,
    parsed_scale_max: float,
) -> tuple[str, float, float]:
    upper_src = source_and_tier.upper()
    for idx_id, (s_min, s_max) in _INDEX_BOUNDS_BY_ID.items():
        if idx_id in upper_src:
            return idx_id, s_min, s_max
    if abs(parsed_scale_max - 2.5) < 1e-6:
        return "WB-WGI", -2.5, 2.5
    return "INDEX", 0.0, parsed_scale_max


def _extract_profile_unranked(bundle: AuditBundleSnapshot) -> JurisdictionPortfolioProfile:
    iso_code = _extract_iso_from_label(bundle.run_record.jurisdiction_label)
    ev_by_id = {ev.evidence_id: ev for ev in bundle.master_evidence_rows}

    # 1. FATF Plenary Monitoring Status (`Slot S2.01`)
    mon_status = "UNRESOLVED"
    mon_sev = 0
    mon_disp = "UNRESOLVED"
    mon_ev_id: str | None = None

    for clm in bundle.atomic_claims:
        if clm.slot_id == "fatf_monitoring_status" and clm.verdict == SlotVerdict.RESOLVED:
            low = clm.validated_fact_claim.lower()
            cited, _ = parse_evidence_ids_display(clm.evidence_ids_display)
            mon_ev_id = cited[0] if cited else None
            if low.startswith("not listed on fatf") or "not listed on fatf high-risk" in low:
                mon_status = "NOT_LISTED"
                mon_sev = 0
                ex_m = _GREY_EXIT_DATE_RE.search(clm.validated_fact_claim)
                mon_disp = f"NOT_LISTED (exited {ex_m.group(1)})" if ex_m else "NOT_LISTED"
            elif "fatf membership of" in low and "suspended" in low:
                mon_status = "MEMBERSHIP_SUSPENDED"
                mon_sev = 2
                mon_disp = "MEMBERSHIP_SUSPENDED"
            elif "listed on fatf high-risk" in low or "call for action" in low:
                mon_status = "HIGH_RISK_CALL_FOR_ACTION"
                mon_sev = 3
                sub = "Countermeasures" if "countermeasures" in low else "EDD"
                mon_disp = f"BLACK_LIST ({sub})"
            elif "under increased monitoring" in low:
                mon_status = "INCREASED_MONITORING"
                mon_sev = 2
                mon_disp = "GREY_LIST (Increased Monitoring)"
            break

    # 2. FATF Consolidated Ratings (deduplicated per unique `R.*` / `IO.*` metric)
    ratings_by_metric: dict[str, str] = {}
    for clm in bundle.atomic_claims:
        if clm.verdict != SlotVerdict.RESOLVED:
            continue
        rm = _FATF_RATING_RE.search(clm.validated_fact_claim)
        if rm:
            ratings_by_metric.setdefault(rm.group(2), rm.group(1))
            continue
        cited, _ = parse_evidence_ids_display(clm.evidence_ids_display)
        for eid in cited:
            ev = ev_by_id.get(eid)
            if ev is not None:
                sm = _FATF_TRUTH_SPAN_RE.match(ev.verbatim_span.strip())
                if sm:
                    ratings_by_metric.setdefault(sm.group(1), sm.group(2))

    tech_metrics = {m: r for m, r in ratings_by_metric.items() if m.startswith("R.")}
    eff_metrics = {m: r for m, r in ratings_by_metric.items() if m.startswith("IO.")}
    nc_list = tuple(sorted((m for m, r in tech_metrics.items() if r == "NC"), key=_metric_sort_key))
    pc_list = tuple(sorted((m for m, r in tech_metrics.items() if r == "PC"), key=_metric_sort_key))
    le_list = tuple(sorted((m for m, r in eff_metrics.items() if r == "LE"), key=_metric_sort_key))
    me_list = tuple(sorted((m for m, r in eff_metrics.items() if r == "ME"), key=_metric_sort_key))

    # 3. Polarity-Normalized Risk & Governance Indices
    index_cells: dict[str, NormalizedIndexCell] = {}
    for clm in bundle.atomic_claims:
        if clm.verdict != SlotVerdict.RESOLVED:
            continue
        im = _INDEX_SCORE_RE.match(clm.validated_fact_claim)
        if not im:
            continue
        cited, _ = parse_evidence_ids_display(clm.evidence_ids_display)
        ev_id = cited[0] if cited else "EV-IDX-UNKNOWN"
        ev = ev_by_id.get(ev_id)
        src_tier = ev.source_and_tier if ev is not None else ""
        scale_max_parsed = float(im.group("scale"))
        idx_id, s_min, s_max = _resolve_index_id_and_bounds(src_tier, scale_max_parsed)
        lbl = im.group("label").strip()
        ind_key = f"{idx_id}::{lbl}"
        if ind_key in index_cells:
            continue
        raw_val = float(im.group("val"))
        pol = im.group("polarity").upper()
        norm_risk = normalize_index_score_to_risk_0_100(
            numeric_value=raw_val,
            scale_min=s_min,
            scale_max=s_max,
            polarity=pol,
        )
        index_cells[ind_key] = NormalizedIndexCell(
            indicator_key=ind_key,
            index_id=idx_id,
            indicator_label=lbl,
            raw_value=raw_val,
            scale_min=s_min,
            scale_max=s_max,
            vintage_year=int(im.group("vintage")),
            polarity=pol,
            normalized_risk_0_100=norm_risk,
            evidence_id=ev_id,
        )

    mean_idx_risk: float | None = None
    if index_cells:
        mean_idx_risk = round(
            sum(c.normalized_risk_0_100 for c in index_cells.values()) / len(index_cells),
            2,
        )

    # 4. Sovereign & Multilateral Sanctions / FinCEN Flags (`Table ΠA`)
    country_display_name = (
        bundle.run_record.jurisdiction_label.split("(")[0].strip().lower()
    )
    sanctions_map: dict[str, SanctionsAuthorityCell] = {}
    for auth_src_id, _, slot_tokens in SANCTIONS_AUTHORITY_COLUMNS:
        active_ev: str | None = None
        active_count: int | None = None
        active_anchor_text = ""
        active_claim_text = ""
        absence_ev: str | None = None

        for clm in bundle.atomic_claims:
            cited, _ = parse_evidence_ids_display(clm.evidence_ids_display)
            matches_ev_source = False
            matched_eid: str | None = None
            matched_anchor = ""
            for eid in cited:
                ev = ev_by_id.get(eid)
                if eid.startswith(f"EV-WEB-{auth_src_id}_") or (
                    ev is not None and auth_src_id in ev.source_and_tier
                ):
                    matches_ev_source = True
                    matched_eid = eid
                    matched_anchor = ev.location_anchor if ev is not None else ""
                    break

            sid_low = clm.slot_id.lower()
            matches_slot_tok = any(tok in sid_low for tok in slot_tokens)
            if not (matches_ev_source or matches_slot_tok):
                continue

            if clm.verdict == SlotVerdict.PROVEN_ABSENCE or _ZERO_ACTIVE_RE.search(
                clm.validated_fact_claim
            ):
                if absence_ev is None:
                    absence_ev = matched_eid or (cited[0] if cited else None)
                continue

            if clm.verdict in (SlotVerdict.RESOLVED, SlotVerdict.CONTESTED) and matches_ev_source:
                if active_ev is None:
                    active_ev = matched_eid
                    active_anchor_text = matched_anchor
                    active_claim_text = clm.validated_fact_claim
                cnt_m = _ACTIVE_COUNT_RE.search(clm.validated_fact_claim)
                if cnt_m:
                    cnt_val = int(cnt_m.group(1))
                    if active_count is None or cnt_val > active_count:
                        active_count = cnt_val

        if active_ev is not None:
            combined_low = f"{active_anchor_text} {active_claim_text}".lower()
            if active_count is not None:
                badge = f"ACTIVE ({active_count})"
            elif auth_src_id == "US-FINCEN-ADV":
                if any(
                    tok in combined_low
                    for tok in ("section 311", "9714", "2313a", "primary money laundering concern")
                ):
                    badge = "SPECIAL_MEASURE"
                else:
                    badge = "ADVISORY_CITED"
            elif auth_src_id == "US-OFAC":
                if country_display_name and f"{country_display_name} sanctions" in combined_low:
                    badge = "ACTIVE_PROGRAM"
                else:
                    badge = "NEXUS_CITED"
            else:
                badge = "ACTIVE"
            sanctions_map[auth_src_id] = SanctionsAuthorityCell(
                authority_source_id=auth_src_id,
                status="ACTIVE",
                detail_badge=badge,
                evidence_id=active_ev,
            )
        elif absence_ev is not None:
            sanctions_map[auth_src_id] = SanctionsAuthorityCell(
                authority_source_id=auth_src_id,
                status="PROVEN_ABSENCE",
                detail_badge="PROVEN_ABSENCE",
                evidence_id=absence_ev,
            )
        else:
            sanctions_map[auth_src_id] = SanctionsAuthorityCell(
                authority_source_id=auth_src_id,
                status="NONE_RESOLVED",
                detail_badge="NONE_RESOLVED",
                evidence_id=None,
            )

    active_sanc_cnt = sum(1 for c in sanctions_map.values() if c.status == "ACTIVE")

    # 5. Slot verdicts & per-section coverage
    res_cnt = sum(1 for c in bundle.atomic_claims if c.verdict == SlotVerdict.RESOLVED)
    abs_cnt = sum(1 for c in bundle.atomic_claims if c.verdict == SlotVerdict.PROVEN_ABSENCE)
    cont_cnt = sum(1 for c in bundle.atomic_claims if c.verdict == SlotVerdict.CONTESTED)
    gap_cnt = sum(1 for c in bundle.atomic_claims if c.verdict == SlotVerdict.UNPUBLISHED_GAP)

    sec_cov: dict[str, tuple[int, int, int]] = {}
    if bundle.rollup_rows:
        for rr in bundle.rollup_rows:
            sec_cov[rr.section_id] = (
                rr.resolved_count + rr.proven_absence_count,
                rr.active_slots,
                rr.contested_count,
            )
    else:
        by_s: dict[str, list] = {}
        for c in bundle.atomic_claims:
            by_s.setdefault(c.section_id, []).append(c)
        for sid, s_claims in by_s.items():
            sec_cov[sid] = (
                sum(
                    1
                    for x in s_claims
                    if x.verdict in (SlotVerdict.RESOLVED, SlotVerdict.PROVEN_ABSENCE)
                ),
                len(s_claims),
                sum(1 for x in s_claims if x.verdict == SlotVerdict.CONTESTED),
            )

    return JurisdictionPortfolioProfile(
        rank=0,
        jurisdiction_iso=iso_code,
        jurisdiction_label=bundle.run_record.jurisdiction_label,
        run_id=bundle.run_record.run_id,
        min_pub_date=bundle.run_record.min_pub_date,
        deliverable_sha256=bundle.run_record.deliverable_sha256,
        fatf_monitoring_status=mon_status,
        fatf_monitoring_severity=mon_sev,
        fatf_monitoring_display=mon_disp,
        fatf_monitoring_evidence_id=mon_ev_id,
        fatf_technical_total=len(tech_metrics),
        fatf_nc_metrics=nc_list,
        fatf_pc_metrics=pc_list,
        fatf_effectiveness_total=len(eff_metrics),
        fatf_le_metrics=le_list,
        fatf_me_metrics=me_list,
        mean_normalized_index_risk=mean_idx_risk,
        active_sanctions_authority_count=active_sanc_cnt,
        sanctions_by_authority=sanctions_map,
        index_cells_by_key=index_cells,
        active_slots=len(bundle.atomic_claims),
        resolved_slots=res_cnt,
        proven_absence_slots=abs_cnt,
        contested_slots=cont_cnt,
        unpublished_gap_slots=gap_cnt,
        unique_evidence_count=bundle.run_record.unique_evidence_count,
        section_coverage_by_id=sec_cov,
    )


def _profile_severity_sort_key(
    p: JurisdictionPortfolioProfile,
) -> tuple[int, int, int, float, int, str]:
    total_fatf_bottlenecks = (
        p.fatf_technical_bottleneck_count + p.fatf_effectiveness_bottleneck_count
    )
    idx_val = p.mean_normalized_index_risk if p.mean_normalized_index_risk is not None else -1.0
    return (
        -p.fatf_monitoring_severity,
        -p.active_sanctions_authority_count,
        -total_fatf_bottlenecks,
        -idx_val,
        -p.contested_slots,
        p.jurisdiction_iso,
    )


def benchmark_audit_bundles(
    bundles: Sequence[AuditBundleSnapshot],
    *,
    benchmark_title: str | None = None,
    generated_at: str | None = None,
) -> PortfolioBenchmarkDeliverable:
    """
    Compile a deterministic `PortfolioBenchmarkDeliverable` comparing 2+ `AuditBundleSnapshot`s.
    """
    if len(bundles) < 2:
        raise ValueError(
            f"benchmark_audit_bundles requires at least 2 jurisdiction bundles (got {len(bundles)})."
        )

    unranked = [_extract_profile_unranked(b) for b in bundles]
    sorted_unranked = sorted(unranked, key=_profile_severity_sort_key)

    ranked_profiles = tuple(
        JurisdictionPortfolioProfile(
            rank=idx,
            jurisdiction_iso=p.jurisdiction_iso,
            jurisdiction_label=p.jurisdiction_label,
            run_id=p.run_id,
            min_pub_date=p.min_pub_date,
            deliverable_sha256=p.deliverable_sha256,
            fatf_monitoring_status=p.fatf_monitoring_status,
            fatf_monitoring_severity=p.fatf_monitoring_severity,
            fatf_monitoring_display=p.fatf_monitoring_display,
            fatf_monitoring_evidence_id=p.fatf_monitoring_evidence_id,
            fatf_technical_total=p.fatf_technical_total,
            fatf_nc_metrics=p.fatf_nc_metrics,
            fatf_pc_metrics=p.fatf_pc_metrics,
            fatf_effectiveness_total=p.fatf_effectiveness_total,
            fatf_le_metrics=p.fatf_le_metrics,
            fatf_me_metrics=p.fatf_me_metrics,
            mean_normalized_index_risk=p.mean_normalized_index_risk,
            active_sanctions_authority_count=p.active_sanctions_authority_count,
            sanctions_by_authority=p.sanctions_by_authority,
            index_cells_by_key=p.index_cells_by_key,
            active_slots=p.active_slots,
            resolved_slots=p.resolved_slots,
            proven_absence_slots=p.proven_absence_slots,
            contested_slots=p.contested_slots,
            unpublished_gap_slots=p.unpublished_gap_slots,
            unique_evidence_count=p.unique_evidence_count,
            section_coverage_by_id=p.section_coverage_by_id,
        )
        for idx, p in enumerate(sorted_unranked, start=1)
    )

    ind_seen: dict[str, tuple[str, str, str]] = {}
    for p in ranked_profiles:
        for ind_key, cell in sorted(p.index_cells_by_key.items()):
            if ind_key not in ind_seen:
                ind_seen[ind_key] = (ind_key, cell.index_id, cell.indicator_label)

    sec_seen: dict[str, str] = {}
    for b in bundles:
        for rr in b.rollup_rows:
            if rr.section_id not in sec_seen:
                sec_seen[rr.section_id] = rr.section_title
    for b in bundles:
        for clm in b.atomic_claims:
            if clm.section_id not in sec_seen:
                sec_seen[clm.section_id] = clm.section_id.replace("_", " ").title()

    title = benchmark_title or (
        f"Multi-Country Financial Crimes Risk Benchmark ({len(ranked_profiles)} Jurisdictions)"
    )
    gen_ts = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    provisional = PortfolioBenchmarkDeliverable(
        schema_version=PORTFOLIO_BENCHMARK_SCHEMA_VERSION,
        benchmark_title=title,
        generated_at=gen_ts,
        profiles=ranked_profiles,
        indicator_catalog=tuple(ind_seen.values()),
        section_catalog=tuple(sec_seen.items()),
        payload_sha256="",
    )
    digest = compute_portfolio_benchmark_sha256(provisional._unsigned_dict())
    return PortfolioBenchmarkDeliverable(
        schema_version=PORTFOLIO_BENCHMARK_SCHEMA_VERSION,
        benchmark_title=title,
        generated_at=gen_ts,
        profiles=ranked_profiles,
        indicator_catalog=tuple(ind_seen.values()),
        section_catalog=tuple(sec_seen.items()),
        payload_sha256=digest,
    )


def benchmark_audit_spine_jurisdictions(
    store: AuditSpineStore,
    jurisdictions: Sequence[str],
    *,
    specs_by_id: Mapping[str, SubjectMapSpec] | None = None,
    benchmark_title: str | None = None,
    generated_at: str | None = None,
) -> PortfolioBenchmarkDeliverable:
    """
    Fetch the latest persisted `AuditSpineStore` run for each jurisdiction in `jurisdictions`
    and compile a `PortfolioBenchmarkDeliverable`.
    """
    bundles: list[AuditBundleSnapshot] = []
    for jur in jurisdictions:
        runs = store.list_runs_for_jurisdiction(jur, limit=1)
        if not runs:
            raise KeyError(f"No persisted AuditSpineStore run found for jurisdiction {jur!r}.")
        bundles.append(build_audit_bundle_from_spine(store, runs[0].run_id, specs_by_id=specs_by_id))
    return benchmark_audit_bundles(
        bundles,
        benchmark_title=benchmark_title,
        generated_at=generated_at,
    )


def load_portfolio_benchmark_json(
    input_path: Path | str,
    *,
    verify_digest: bool = True,
) -> dict[str, Any]:
    """Load and optionally verify the cryptographic `payload_sha256` of a benchmark JSON file."""
    raw = json.loads(Path(input_path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Portfolio benchmark JSON root must be a JSON object.")
    if verify_digest:
        verify_portfolio_benchmark_dict(raw, strict=True)
    return raw
