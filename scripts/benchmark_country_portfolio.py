#!/usr/bin/env python3
"""
Multi-Country Portfolio Risk Benchmarking & Comparative Matrix CLI (`UD-032`, `UD-034`).

Delegates directly to `fincrime_research.cli:benchmark_portfolio_main` (`fincrime-benchmark`).
"""

from __future__ import annotations

from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.cli import benchmark_portfolio_main


if __name__ == "__main__":
    benchmark_portfolio_main()
