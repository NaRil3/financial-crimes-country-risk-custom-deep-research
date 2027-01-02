#!/usr/bin/env python3
"""
Standalone Zero-Database Offline Audit Bundle & Portfolio Benchmark Verifier CLI (`UD-034`, M20).

Examples:
    python3 scripts/verify_audit_bundle.py examples/dossiers/panama_pa_bundle.json
    python3 scripts/verify_audit_bundle.py examples/dossiers/*_bundle.json examples/benchmarks/*.json
"""

from __future__ import annotations

from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.cli import verify_bundle_main


if __name__ == "__main__":
    verify_bundle_main()
