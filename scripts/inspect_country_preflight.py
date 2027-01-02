#!/usr/bin/env python3
"""
Zero-LLM Step-0 Pre-Flight Country Risk Dossier CLI (`UD-002`, `UD-013`, `UD-034`).

Delegates directly to `fincrime_research.cli:inspect_preflight_main` (`fincrime-preflight`).
"""

from __future__ import annotations

from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.cli import inspect_preflight_main


if __name__ == "__main__":
    inspect_preflight_main()
