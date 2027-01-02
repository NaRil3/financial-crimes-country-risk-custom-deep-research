"""
Portable unit and CI integrity tests for Milestones M18 & M19 (`UD-032`, `LD-026`, `LD-027`):
  - Polarity-normalized `[0.0, 100.0]` index risk scaling across heterogeneous bounds and polarities
    (`WB-WGI` `[-2.5, +2.5]`, `TI-CPI` `[0, 100]`, `GITOC-OCI` `[1, 10]`, `BASEL-AML` `[0, 10]`).
  - Multi-Country Portfolio Risk Benchmarking (`benchmark_audit_bundles`,
    `benchmark_audit_spine_jurisdictions`), metric-deduplicated FATF bottleneck counting,
    lexicographic severity sorting, `Table Π0`–`ΠC` Markdown output, and `payload_sha256` tamper
    detection.
  - Cryptographic `SHA-256` attestation (`deliverable_sha256` & `payload_sha256`) and strict
    `Apache-2.0` clean-room licensing verification across all committed `examples/` deliverables.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from fincrime_research.models import (
    AuthorityTier,
    SlotClass,
    SlotVerdict,
    TemporalMode,
)
from fincrime_research.specs.subject_map import (
    ResolutionMechanism,
    SectionTaxonomyCategory,
    SubjectMapSpec,
    SubjectSlotSpec,
)
from fincrime_research.validation import (
    PORTFOLIO_BENCHMARK_SCHEMA_VERSION,
    AuditSpineStore,
    EvidenceLedgerRow,
    ResolvedSectionDeliverable,
    SectionMatrixRow,
    benchmark_audit_spine_jurisdictions,
    compile_country_dossier,
    load_audit_bundle_json,
    load_portfolio_benchmark_json,
    normalize_index_score_to_risk_0_100,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_NON_COMMERCIAL_TOKENS: tuple[str, ...] = (
    "BASEL-AML",
    "GITOC-OCI",
    "TI-CPI",
    "TJN-FSI",
    "TJN-CTHI",
)


def test_normalize_index_score_to_risk_0_100_across_scales_and_polarities() -> None:
    # WB-WGI: [-2.5, +2.5], HIGHER_IS_LOWER_RISK
    assert (
        normalize_index_score_to_risk_0_100(
            numeric_value=-2.5,
            scale_min=-2.5,
            scale_max=2.5,
            polarity="HIGHER_IS_LOWER_RISK",
        )
        == 100.0
    )
    assert (
        normalize_index_score_to_risk_0_100(
            numeric_value=2.5,
            scale_min=-2.5,
            scale_max=2.5,
            polarity="HIGHER_IS_LOWER_RISK",
        )
        == 0.0
    )
    assert (
        normalize_index_score_to_risk_0_100(
            numeric_value=-1.0,
            scale_min=-2.5,
            scale_max=2.5,
            polarity="HIGHER_IS_LOWER_RISK",
        )
        == 70.0
    )

    # TI-CPI: [0, 100], HIGHER_IS_LOWER_RISK (33 -> 67.0 risk)
    assert (
        normalize_index_score_to_risk_0_100(
            numeric_value=33.0,
            scale_min=0.0,
            scale_max=100.0,
            polarity="HIGHER_IS_LOWER_RISK",
        )
        == 67.0
    )

    # GITOC-OCI: [1, 10], split polarity (Criminality vs. Resilience)
    assert (
        normalize_index_score_to_risk_0_100(
            numeric_value=7.3,
            scale_min=1.0,
            scale_max=10.0,
            polarity="HIGHER_IS_HIGHER_RISK",
        )
        == 70.0
    )
    assert (
        normalize_index_score_to_risk_0_100(
            numeric_value=5.5,
            scale_min=1.0,
            scale_max=10.0,
            polarity="HIGHER_IS_LOWER_RISK",
        )
        == 50.0
    )

    # BASEL-AML: [0, 10], HIGHER_IS_HIGHER_RISK
    assert (
        normalize_index_score_to_risk_0_100(
            numeric_value=6.45,
            scale_min=0.0,
            scale_max=10.0,
            polarity="HIGHER_IS_HIGHER_RISK",
        )
        == 64.5
    )


def test_portfolio_benchmark_ranking_deduplication_and_tamper_detection(tmp_path: Path) -> None:
    sec_a_spec = SubjectMapSpec(
        section_id="fiu_and_aml_supervision",
        version="1.0",
        title="FIU & AML/CFT Supervision",
        purpose="Baseline AML controls.",
        slots=(
            SubjectSlotSpec(
                slot_id="fatf_monitoring_status",
                description="FATF Plenary status",
                required=True,
                slot_class=SlotClass.COMPLIANCE_RATING,
                minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                temporal_mode=TemporalMode.STRICT_RECENCY,
                resolution=ResolutionMechanism.VALIDATED_CLAIM,
            ),
            SubjectSlotSpec(
                slot_id="r24_rating_sec1",
                description="FATF R.24 Rating",
                required=True,
                slot_class=SlotClass.COMPLIANCE_RATING,
                minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                temporal_mode=TemporalMode.IN_FORCE_VERIFIED,
                resolution=ResolutionMechanism.DETERMINISTIC_FATF_TRUTH,
                fatf_metric="R.24",
            ),
        ),
        must_not_cover=(),
        taxonomy_category=SectionTaxonomyCategory.FOUNDATIONAL_CONTROL_BASELINE,
    )
    sec_b_spec = SubjectMapSpec(
        section_id="beneficial_ownership_and_transparency",
        version="1.0",
        title="Beneficial Ownership Transparency",
        purpose="Corporate transparency & WGI.",
        slots=(
            SubjectSlotSpec(
                slot_id="r24_rating_dup",
                description="FATF R.24 Rating (shared across sections)",
                required=True,
                slot_class=SlotClass.COMPLIANCE_RATING,
                minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                temporal_mode=TemporalMode.IN_FORCE_VERIFIED,
                resolution=ResolutionMechanism.DETERMINISTIC_FATF_TRUTH,
                fatf_metric="R.24",
            ),
            SubjectSlotSpec(
                slot_id="wgi_cc",
                description="WB-WGI Control of Corruption",
                required=True,
                slot_class=SlotClass.RISK_INDEX,
                minimum_tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
                temporal_mode=TemporalMode.STRICT_RECENCY,
                resolution=ResolutionMechanism.DETERMINISTIC_INDEX_VAULT,
                index_id="WB-WGI",
                indicator_id="GOV_WGI_CC.EST",
            ),
            SubjectSlotSpec(
                slot_id="un_sanctions_slot",
                description="UN Sanctions",
                required=True,
                slot_class=SlotClass.SANCTIONS_DESIGNATION,
                minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
                temporal_mode=TemporalMode.STRICT_RECENCY,
                resolution=ResolutionMechanism.VALIDATED_CLAIM,
            ),
        ),
        must_not_cover=(),
        taxonomy_category=SectionTaxonomyCategory.FOUNDATIONAL_CONTROL_BASELINE,
    )

    def _build_country_dossier(
        label: str,
        mon_claim: str,
        r24_rating: str,
        wgi_val: float,
        un_active: bool,
    ):
        iso = label.split("(")[1].rstrip(")")
        s1 = ResolvedSectionDeliverable(
            jurisdiction_label=label,
            section_spec=sec_a_spec,
            matrix_rows=(
                SectionMatrixRow(
                    slot_id="fatf_monitoring_status",
                    required_subject="FATF Plenary status",
                    validated_fact_claim=mon_claim,
                    effective_as_of="2026-10-30",
                    tier_and_lens="T1 · GLOBAL",
                    verdict=SlotVerdict.RESOLVED,
                    evidence_ids_display=f"`EV-WEB-FATF-MER-FUR_{iso}`",
                ),
                SectionMatrixRow(
                    slot_id="r24_rating_sec1",
                    required_subject="FATF R.24 Rating",
                    validated_fact_claim=f"Rated {r24_rating} on R.24 under 2013 Methodology.",
                    effective_as_of="2023-09-01",
                    tier_and_lens="T1 · GLOBAL",
                    verdict=SlotVerdict.RESOLVED,
                    evidence_ids_display=f"`EV-FATF-TRUTH-{iso}-R.24`",
                ),
            ),
            evidence_rows=(
                EvidenceLedgerRow(f"EV-WEB-FATF-MER-FUR_{iso}", "FATF-MER-FUR · T1", "2026-10-30", "L1", mon_claim, "A:T1"),
                EvidenceLedgerRow(f"EV-FATF-TRUTH-{iso}-R.24", "FATF · T1", "2023-09-01", "truth", f"R.24: {r24_rating}", "A:T1"),
            ),
            rejection_rows=(),
        )
        un_row = (
            SectionMatrixRow(
                slot_id="un_sanctions_slot",
                required_subject="UN Sanctions",
                validated_fact_claim=f"The UN list records 18 active UNSCR designations linked to {iso}.",
                effective_as_of="2026-10-01",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.RESOLVED,
                evidence_ids_display=f"`EV-WEB-UN-SANCTIONS_{iso}`",
            )
            if un_active
            else SectionMatrixRow(
                slot_id="un_sanctions_slot",
                required_subject="UN Sanctions",
                validated_fact_claim="No active UNSCR designations.",
                effective_as_of="2026-10-01",
                tier_and_lens="T1 · GLOBAL",
                verdict=SlotVerdict.PROVEN_ABSENCE,
                evidence_ids_display=f"`EV-WEB-UN-SANCTIONS_{iso}`",
            )
        )
        s2 = ResolvedSectionDeliverable(
            jurisdiction_label=label,
            section_spec=sec_b_spec,
            matrix_rows=(
                SectionMatrixRow(
                    slot_id="r24_rating_dup",
                    required_subject="FATF R.24 Rating (shared across sections)",
                    validated_fact_claim=f"Rated {r24_rating} on R.24 under 2013 Methodology.",
                    effective_as_of="2023-09-01",
                    tier_and_lens="T1 · GLOBAL",
                    verdict=SlotVerdict.RESOLVED,
                    evidence_ids_display=f"`EV-FATF-TRUTH-{iso}-R.24`",
                ),
                SectionMatrixRow(
                    slot_id="wgi_cc",
                    required_subject="WB-WGI Control of Corruption",
                    validated_fact_claim=(
                        f"Control of Corruption (-2.5 to +2.5) score: {wgi_val:.2f} / 2.5 "
                        f"(2025 vintage, HIGHER_IS_LOWER_RISK)."
                    ),
                    effective_as_of="2025",
                    tier_and_lens="T2 · GLOBAL",
                    verdict=SlotVerdict.RESOLVED,
                    evidence_ids_display=f"`EV-IDX-wgi-{iso}`",
                ),
                un_row,
            ),
            evidence_rows=(
                EvidenceLedgerRow(f"EV-FATF-TRUTH-{iso}-R.24", "FATF · T1", "2023-09-01", "truth", f"R.24: {r24_rating}", "A:T1"),
                EvidenceLedgerRow(f"EV-IDX-wgi-{iso}", "WB-WGI (`indices_vault.db`) · T2", "2025", "REST", f"{wgi_val:.2f}", "A:T2"),
                EvidenceLedgerRow(f"EV-WEB-UN-SANCTIONS_{iso}", "UN-SANCTIONS · T1", "2026-10-01", "L1", "UNSC", "A:T1"),
            ),
            rejection_rows=(),
        )
        return compile_country_dossier((s1, s2), min_pub_date="2023-01-01")

    d_mt = _build_country_dossier(
        "Malta (MT)",
        "Not listed on FATF High-Risk Jurisdictions ('Black List') or Jurisdictions under Increased Monitoring ('Grey List') as of 2026-10-30; previously exited on 2022-06-17.",
        "LC",
        0.50,
        False,
    )
    d_pa = _build_country_dossier(
        "Panama (PA)",
        "Not listed on FATF High-Risk Jurisdictions ('Black List') or Jurisdictions under Increased Monitoring ('Grey List') as of 2026-10-30; previously exited on 2023-10-27.",
        "PC",
        -0.50,
        False,
    )
    d_ir = _build_country_dossier(
        "Iran (IR)",
        "Listed on FATF High-Risk Jurisdictions Subject to a Call for Action ('Black List') as of 2026-10-30 (subject to a FATF call for countermeasures).",
        "NC",
        -1.25,
        True,
    )

    spine_db = tmp_path / "bench_spine.db"
    with AuditSpineStore(spine_db) as store:
        store.record_dossier_run(d_mt)
        store.record_dossier_run(d_pa)
        store.record_dossier_run(d_ir)
        bench = benchmark_audit_spine_jurisdictions(
            store,
            ("MT", "PA", "IR"),
            specs_by_id={sec_a_spec.section_id: sec_a_spec, sec_b_spec.section_id: sec_b_spec},
        )

    assert bench.schema_version == PORTFOLIO_BENCHMARK_SCHEMA_VERSION
    assert bench.verify_integrity() is True
    assert [p.jurisdiction_iso for p in bench.profiles] == ["IR", "PA", "MT"]

    # R.24 appeared in both sections on PA, but unique metric deduplication must count it once (1/1, not 2/2)
    pa_prof = bench.profiles[1]
    assert pa_prof.fatf_technical_total == 1
    assert pa_prof.fatf_pc_metrics == ("R.24",)
    assert pa_prof.mean_normalized_index_risk == 60.0  # (-0.50 on [-2.5, +2.5]) -> ((2.5 - -0.5)/5)*100 = 60.0

    ir_prof = bench.profiles[0]
    assert ir_prof.sanctions_by_authority["UN-SANCTIONS"].detail_badge == "ACTIVE (18)"

    mt_prof = bench.profiles[2]
    assert mt_prof.sanctions_by_authority["UN-SANCTIONS"].status == "PROVEN_ABSENCE"

    md = bench.to_markdown()
    assert "## Table Π0: Executive Cross-Jurisdiction Posture & Coverage Matrix" in md
    assert "## Table ΠA: Sovereign & Multilateral Sanctions / Special Measures Matrix" in md
    assert "## Table ΠB: Polarity-Normalized Cross-Index Risk Matrix" in md
    assert "## Table ΠC: 10-Section Taxonomy Coverage & Contradiction Matrix" in md

    bench_path = tmp_path / "bench.json"
    bench_path.write_text(bench.to_json(indent=2), encoding="utf-8")
    loaded = load_portfolio_benchmark_json(bench_path, verify_digest=True)
    loaded["profiles"][0]["mean_normalized_index_risk"] = 1.0
    tampered_path = tmp_path / "bench_tampered.json"
    tampered_path.write_text(json.dumps(loaded), encoding="utf-8")
    with pytest.raises(ValueError, match="payload_sha256 mismatch"):
        load_portfolio_benchmark_json(tampered_path, verify_digest=True)


def test_published_examples_cryptographic_integrity_and_cleanroom_licensing() -> None:
    examples_dir = REPO_ROOT / "examples"
    dossiers_dir = examples_dir / "dossiers"
    bundle_paths = sorted(dossiers_dir.glob("*_bundle.json"))
    assert len(bundle_paths) == 4

    for b_path in bundle_paths:
        bundle = load_audit_bundle_json(b_path, verify_digest=True)
        assert bundle.verify_integrity() is True

        md_name = b_path.name.replace("_bundle.json", "_dossier.md")
        md_path = dossiers_dir / md_name
        assert md_path.is_file()
        md_sha = hashlib.sha256(md_path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
        assert bundle.run_record.deliverable_sha256 == md_sha

        # Ensure zero non-commercial index leakage or verbatim FATF book prose chunks
        for ev in bundle.master_evidence_rows:
            for forbidden in FORBIDDEN_NON_COMMERCIAL_TOKENS:
                assert forbidden not in ev.source_and_tier
                assert forbidden not in ev.evidence_id
            if ev.evidence_id.startswith("EV-FATF-"):
                assert ev.evidence_id.startswith("EV-FATF-TRUTH-")

    bench_json = examples_dir / "benchmarks" / "portfolio_benchmark_ir_mx_pa_mt.json"
    bench_dict = load_portfolio_benchmark_json(bench_json, verify_digest=True)
    assert [p["jurisdiction_iso"] for p in bench_dict["profiles"]] == ["IR", "PA", "MX", "MT"]


def test_benchmark_country_portfolio_cli_on_published_examples(tmp_path: Path) -> None:
    bundle_paths = sorted((REPO_ROOT / "examples" / "dossiers").glob("*_bundle.json"))
    out_md = tmp_path / "cli_bench.md"
    out_json = tmp_path / "cli_bench.json"

    res = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "benchmark_country_portfolio.py"),
            "--bundle-jsons",
            *(str(p) for p in bundle_paths),
            "--out",
            str(out_md),
            "--out-json",
            str(out_json),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Table Π0: Executive Cross-Jurisdiction Posture & Coverage Matrix" in res.stdout
    verified = load_portfolio_benchmark_json(out_json, verify_digest=True)
    assert verified["jurisdiction_count"] == 4
