#!/usr/bin/env python3
"""
End-to-End Section Research Runner CLI (`UD-001`..`UD-006`, `UD-013`, `UD-014`, `UD-034`).

Delegates directly to `fincrime_research.cli:run_research_main` (`fincrime-research`).
"""

from __future__ import annotations

from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.cli import run_research_main


if __name__ == "__main__":
    run_research_main()
