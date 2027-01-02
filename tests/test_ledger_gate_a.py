"""Deterministic unit tests for Universal Authority Ledger v0.3 and Validator Gate A."""

import pytest

from fincrime_research.ledger import AuthorityLedgerStore, LEDGER_SOURCES_V03, seed_v03_ledger
from fincrime_research.models import (
    AuthorityTier,
    GateAFailureCode,
    JurisdictionLens,
    SlotClass,
)


@pytest.fixture()
def seeded_store() -> AuthorityLedgerStore:
    store = AuthorityLedgerStore(":memory:")
    inserted = seed_v03_ledger(store)
    assert inserted == len(LEDGER_SOURCES_V03)
    yield store
    store.close()


def test_v03_ratified_sources_present(seeded_store: AuthorityLedgerStore):
    ids = {s.source_id for s in seeded_store.list_sources()}
    # Core v0.2 + newly ratified v0.3 sources (UD-010)
    expected = {
        "FATF-MER-FUR",
        "OECD-WGB",
        "UN-SANCTIONS",
        "US-OFAC",
        "EU-SANCTIONS",
        "UK-OFSI",
        "TI-CPI",
        "BASEL-AML",
        "GITOC-OCI",
        "GFI",
        "TJN-FSI",
        "OXPECKERS",
        "UNODC-ENV",
        "ENV-COMPANIONS",
        "IOSCO-DIRECTORY",
        "US-INCSR",
        "US-FINCEN-ADV",
    }
    assert expected.issubset(ids)


def test_gate_a_rejects_unranked_open_web_blog(seeded_store: AuthorityLedgerStore):
    verdict = seeded_store.validate_gate_a(
        "https://random-aml-regtech-blog.example.com/malta-ubo-rules",
        minimum_tier=AuthorityTier.T3_INVESTIGATIVE_TYPOLOGY,
        slot_class=SlotClass.TYPOLOGY,
    )
    assert not verdict.passed
    assert verdict.failure_code == GateAFailureCode.UNRANKED_DOMAIN


def test_gate_a_enforces_tier_floor_on_statutory_and_rating_slots(seeded_store: AuthorityLedgerStore):
    # T2 risk index (ocindex.net) cannot satisfy a T1 statutory/compliance rating slot
    verdict = seeded_store.validate_gate_a(
        "https://ocindex.net/country/panama",
        minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        slot_class=SlotClass.COMPLIANCE_RATING,
    )
    assert not verdict.passed
    assert verdict.failure_code == GateAFailureCode.TIER_INSUFFICIENT
    assert verdict.tier == AuthorityTier.T2_INSTITUTIONAL_INDEX


def test_gate_a_prevents_slot_class_creep_even_when_tier_matches(seeded_store: AuthorityLedgerStore):
    # Oxpeckers (T3) is valid for environmental crime typologies, never for compliance_rating
    typology_ok = seeded_store.validate_gate_a(
        "https://europe.wildeye.oxpeckers.org/case/123",
        minimum_tier=AuthorityTier.T3_INVESTIGATIVE_TYPOLOGY,
        slot_class=SlotClass.TYPOLOGY,
    )
    assert typology_ok.passed
    assert typology_ok.source_id == "OXPECKERS"

    rating_blocked = seeded_store.validate_gate_a(
        "https://oxpeckers.org/2026/12/platinum-mine-future/",
        minimum_tier=AuthorityTier.T3_INVESTIGATIVE_TYPOLOGY,
        slot_class=SlotClass.COMPLIANCE_RATING,
    )
    assert not rating_blocked.passed
    assert rating_blocked.failure_code == GateAFailureCode.SLOT_CLASS_DISALLOWED


def test_gate_a_preserves_jurisdiction_perspective_lenses(seeded_store: AuthorityLedgerStore):
    ofac = seeded_store.validate_gate_a(
        "https://ofac.treasury.gov/sanctions-programs-and-country-information/iran-sanctions/",
        minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        slot_class=SlotClass.SANCTIONS_DESIGNATION,
    )
    assert ofac.passed
    assert ofac.source_id == "US-OFAC"
    assert ofac.lens == JurisdictionLens.US_CENTRIC

    oecd = seeded_store.validate_gate_a(
        "https://www.oecd.org/en/topics/fighting-foreign-bribery.html",
        minimum_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        slot_class=SlotClass.COMPLIANCE_RATING,
    )
    assert oecd.passed
    assert oecd.source_id == "OECD-WGB"
    assert oecd.lens == JurisdictionLens.GLOBAL_MULTILATERAL
