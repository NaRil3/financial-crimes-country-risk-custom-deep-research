"""
Portable unit tests for Milestone M20 (`UD-034`, `LD-028`):
  - Standalone zero-database MRM Audit Bundle & Portfolio Benchmark verification
    (`verify_json_artifact_file`, `verify_artifact_batch`, `verify_json_artifact_dict`) across all
    5 deterministic control checks (`CHECK_1_PAYLOAD_SHA256` through `CHECK_5_GRAPH_AND_ROLLUP_CLOSURE`).
  - Independent Gate-B `C-03` numeric grounding detection even on re-signed JSON Audit Bundles,
    companion Markdown `deliverable_sha256` drift detection, referential `EV-*` closure, and
    `Table 0` rollup / `InferenceNode` provenance closure.
  - `[project.scripts]` entrypoint registration in `pyproject.toml` (`fincrime-research`,
    `fincrime-diff`, `fincrime-benchmark`, `fincrime-verify`, `fincrime-preflight`) and CLI exit
    codes (`0` vs `2`).
"""

from __future__ import annotations

import copy
import importlib
import json
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest

from fincrime_research.cli import verify_bundle_main
from fincrime_research.validation import (
    compute_bundle_payload_sha256,
    verify_artifact_batch,
    verify_json_artifact_dict,
    verify_json_artifact_file,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_bundle_verifier_passes_all_published_examples_with_companion_markdown() -> None:
    dossier_bundles = sorted((REPO_ROOT / "examples" / "dossiers").glob("*_bundle.json"))
    bench_json = REPO_ROOT / "examples" / "benchmarks" / "portfolio_benchmark_ir_mx_pa_mt.json"
    all_targets = [*dossier_bundles, bench_json]

    all_ok, reports = verify_artifact_batch(all_targets, auto_pair_markdown=True)
    assert all_ok is True
    assert len(reports) == 5

    # Every dossier bundle must have auto-paired its companion *_dossier.md and passed CHECK_2
    for rep in reports[:4]:
        assert rep.overall_passed is True
        c2 = next(c for c in rep.controls if c.check_id == "CHECK_2_DELIVERABLE_SHA256")
        assert c2.status == "PASS"


def test_bundle_verifier_catches_tamper_markdown_drift_ghost_ev_and_resigned_c03_hallucination(
    tmp_path: Path,
) -> None:
    pa_bundle_path = REPO_ROOT / "examples" / "dossiers" / "panama_pa_bundle.json"
    pa_md_path = REPO_ROOT / "examples" / "dossiers" / "panama_pa_dossier.md"
    base_payload = json.loads(pa_bundle_path.read_text(encoding="utf-8"))

    # 1. Companion Markdown modified by 1 byte -> CHECK_2_DELIVERABLE_SHA256 FAIL
    drifted_md = tmp_path / "drifted.md"
    drifted_md.write_text(
        pa_md_path.read_text(encoding="utf-8") + "\n<!-- unauthorized edit -->\n",
        encoding="utf-8",
    )
    rep_md = verify_json_artifact_file(pa_bundle_path, markdown_path=drifted_md)
    assert rep_md.overall_passed is False
    assert any(v.check_id == "CHECK_2_DELIVERABLE_SHA256" for v in rep_md.violations)

    # 2. Re-signed bundle with hallucinated $99,500,000 figure in an EV-WEB-* claim ->
    # CHECK_1_PAYLOAD_SHA256 PASSES, but CHECK_4_NUMERIC_AND_GATE_INVARIANT CATCHES IT!
    resigned_c03 = copy.deepcopy(base_payload)
    web_claim = next(
        c
        for c in resigned_c03["atomic_claims"]
        if c["verdict"] == "RESOLVED"
        and any(eid.startswith("EV-WEB-") for eid in c["cited_evidence_ids"])
    )
    web_claim["validated_fact_claim"] += " Administrative fine imposed: $99,500,000."
    resigned_c03["payload_sha256"] = compute_bundle_payload_sha256(resigned_c03)

    rep_c03 = verify_json_artifact_dict(resigned_c03, target_label="resigned_c03.json")
    assert rep_c03.overall_passed is False
    c1 = next(c for c in rep_c03.controls if c.check_id == "CHECK_1_PAYLOAD_SHA256")
    assert c1.status == "PASS"
    assert any(
        v.check_id == "CHECK_4_NUMERIC_AND_GATE_INVARIANT" and "99500000" in v.detail
        for v in rep_c03.violations
    )

    # 3. Re-signed bundle with ghost EV-WEB-missing citation & corrupted Table 0 rollup count ->
    # CHECK_3_EVIDENCE_CLOSURE and CHECK_5_GRAPH_AND_ROLLUP_CLOSURE both FAIL
    resigned_broken = copy.deepcopy(base_payload)
    resigned_broken["atomic_claims"][0]["evidence_ids_display"] = "`EV-WEB-ghost-999`"
    resigned_broken["atomic_claims"][0]["cited_evidence_ids"] = ["EV-WEB-ghost-999"]
    resigned_broken["rollup_rows"][0]["resolved_count"] = 999
    resigned_broken["payload_sha256"] = compute_bundle_payload_sha256(resigned_broken)

    rep_broken = verify_json_artifact_dict(resigned_broken, target_label="resigned_broken.json")
    assert rep_broken.overall_passed is False
    viol_checks = {v.check_id for v in rep_broken.violations}
    assert "CHECK_3_EVIDENCE_CLOSURE" in viol_checks
    assert "CHECK_5_GRAPH_AND_ROLLUP_CLOSURE" in viol_checks
    assert "## Table V2: Verification Violations & Tamper Findings" in rep_broken.to_markdown()


def test_pyproject_console_entrypoints_and_verify_cli_exit_codes(tmp_path: Path) -> None:
    pyproject_data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    scripts_cfg = pyproject_data["project"]["scripts"]
    expected_commands = {
        "fincrime-research",
        "fincrime-diff",
        "fincrime-benchmark",
        "fincrime-verify",
        "fincrime-preflight",
    }
    assert set(scripts_cfg.keys()) == expected_commands

    for cmd_name, target in scripts_cfg.items():
        mod_name, _, fn_name = target.partition(":")
        mod = importlib.import_module(mod_name)
        fn = getattr(mod, fn_name, None)
        assert callable(fn), f"Entrypoint {cmd_name} -> {target} is not callable"

    # CLI exit code 0 on valid published example
    pa_bundle_path = REPO_ROOT / "examples" / "dossiers" / "panama_pa_bundle.json"
    cert_md = tmp_path / "cert.md"
    cert_json = tmp_path / "cert.json"
    res_ok = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "verify_audit_bundle.py"),
            str(pa_bundle_path),
            "--out",
            str(cert_md),
            "--out-json",
            str(cert_json),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "VERIFIED_PASS" in res_ok.stdout
    cert_payload = json.loads(cert_json.read_text(encoding="utf-8"))
    assert cert_payload["overall_passed"] is True

    # CLI exit code 2 on tampered JSON bundle
    tampered = json.loads(pa_bundle_path.read_text(encoding="utf-8"))
    tampered["header"]["jurisdiction_label"] = "Tampered (XX)"
    tampered_path = tmp_path / "tampered_bundle.json"
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        verify_bundle_main([str(tampered_path), "--no-auto-markdown"])
    assert exc_info.value.code == 2
