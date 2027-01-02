#!/usr/bin/env python3
"""
Run-to-Run Country Risk Dossier Delta & JSON Audit Bundle Exporter CLI (`UD-030`, `UD-034`).

Delegates directly to `fincrime_research.cli:diff_dossiers_main` (`fincrime-diff`).
"""

from __future__ import annotations

from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.cli import diff_dossiers_main


if __name__ == "__main__":
    diff_dossiers_main()
