"""Unit tests for Milestone M3: Multi-vintage INCSR ingestion and supersession graph (`UD-003`)."""

from __future__ import annotations

from fincrime_research.models import JurisdictionLens
from fincrime_research.vault import IncsrVintageStore

INCSR_2024_V2 = """# 2024 INCSR Volume II: Money Laundering

## Country Reports

## Panama

Panama remains a regional financial and trade hub exposed to trade-based money laundering through the Colon Free Zone. In 2023, Panamanian authorities increased beneficial ownership filings in the private UBO system.

## Malta

Malta strengthened risk-based supervision of gaming and virtual financial asset service providers following its action plan completion, increasing FIAU administrative enforcement capacity.
"""

INCSR_2026_V2 = """# 2026 INCSR Volume II: Money Laundering

## Panama

Panama enacted enhanced customs-FIU data sharing in 2025 targeting Colon Free Zone trade misinvoicing and bulk cash smuggling, though prosecutions of complex TBML networks remain limited.

## Malta

Malta maintained active supervision across corporate service providers and remote gaming operators throughout 2025, issuing targeted remediation directives on beneficial ownership verification.
"""


def test_incsr_multi_vintage_supersession_and_fts_search():
    with IncsrVintageStore(":memory:") as store:
        c_2024 = store.ingest_vintage_markdown(
            INCSR_2024_V2,
            vintage_year=2024,
            volume="VOL2_MONEY_LAUNDERING",
            source_url="https://www.state.gov/2024-incsr-vol2/",
        )
        c_2026 = store.ingest_vintage_markdown(
            INCSR_2026_V2,
            vintage_year=2026,
            volume="VOL2_MONEY_LAUNDERING",
            source_url="https://www.state.gov/2026-incsr-vol2/",
        )
        assert c_2024 == 2
        assert c_2026 == 2

        active_pa = store.query_active_chapters("PA", fts_query="misinvoicing")
        assert len(active_pa) == 1
        ch = active_pa[0]
        assert ch.vintage_year == 2026
        assert ch.evidence_id == "EV-INCSR-INCSR_2026_V2_PA"
        assert ch.supersedes_chapter_id == "INCSR_2024_V2_PA"
        assert ch.is_superseded is False
        assert ch.lens == JurisdictionLens.US_CENTRIC

        hist = store.get_country_vintage_history("Panama", volume="VOL2_MONEY_LAUNDERING")
        assert [(h.vintage_year, h.is_superseded, h.supersedes_chapter_id) for h in hist] == [
            (2024, True, None),
            (2026, False, "INCSR_2024_V2_PA"),
        ]
