"""Core Audit Spine and Authority Ledger domain primitives."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntEnum


class AuthorityTier(IntEnum):
    """Evidentiary authority ranking (lower numeric rank = stronger authority)."""

    T1_STATUTORY_SUPRANATIONAL = 1
    T2_INSTITUTIONAL_INDEX = 2
    T3_INVESTIGATIVE_TYPOLOGY = 3

    def satisfies(self, minimum_required: AuthorityTier) -> bool:
        """Return True if this source tier meets or exceeds minimum_required."""
        return int(self) <= int(minimum_required)


class IngestionMode(str, Enum):
    LOCAL_SQLITE = "LOCAL_SQLITE"
    OFFICIAL_FEED_API = "OFFICIAL_FEED_API"
    VINTAGE_CORPUS = "VINTAGE_CORPUS"
    SITEMAP_DELTA = "SITEMAP_DELTA"
    SPA_TEMPLATE_OR_BULK = "SPA_TEMPLATE_OR_BULK"
    LIVE_CRAWLBERG = "LIVE_CRAWLBERG"


class SupersessionRule(str, Enum):
    PRECOMPUTED_GRAPH = "PRECOMPUTED_GRAPH"
    SNAPSHOT_REPLACE = "SNAPSHOT_REPLACE"
    ANNUAL_VINTAGE = "ANNUAL_VINTAGE"
    APPEND_ONLY_TIMELINE = "APPEND_ONLY_TIMELINE"


class JurisdictionLens(str, Enum):
    GLOBAL_MULTILATERAL = "GLOBAL_MULTILATERAL"
    DOMESTIC_PRIMARY = "DOMESTIC_PRIMARY"
    US_CENTRIC = "US_CENTRIC"
    EU_CENTRIC = "EU_CENTRIC"
    UK_CENTRIC = "UK_CENTRIC"
    NGO_CIVIL_SOCIETY = "NGO_CIVIL_SOCIETY"


class SlotClass(str, Enum):
    STATUTORY = "statutory"
    COMPLIANCE_RATING = "compliance_rating"
    SANCTIONS_DESIGNATION = "sanctions_designation"
    SUPERVISORY_EFFECTIVENESS = "supervisory_effectiveness"
    RISK_INDEX = "risk_index"
    TYPOLOGY = "typology"
    INCIDENT_ENFORCEMENT = "incident_enforcement"
    MACRO_CONTEXT = "macro_context"


class TemporalMode(str, Enum):
    STRICT_RECENCY = "STRICT_RECENCY"
    IN_FORCE_VERIFIED = "IN_FORCE_VERIFIED"


class SlotVerdict(str, Enum):
    RESOLVED = "RESOLVED"
    CONTESTED = "CONTESTED"
    PROVEN_ABSENCE = "PROVEN_ABSENCE"
    UNPUBLISHED_GAP = "UNPUBLISHED_GAP"


class GateAFailureCode(str, Enum):
    UNRANKED_DOMAIN = "TIER_VIOLATION_UNRANKED_DOMAIN"
    TIER_INSUFFICIENT = "TIER_VIOLATION_INSUFFICIENT_RANK"
    SLOT_CLASS_DISALLOWED = "CLASS_MISMATCH"


@dataclass(frozen=True)
class LedgerSource:
    """Human-vetted entry in the Universal Authority Ledger."""

    source_id: str
    name: str
    tier: AuthorityTier
    domains: tuple[str, ...]
    ingestion_mode: IngestionMode
    supersession_rule: SupersessionRule
    lens: JurisdictionLens
    allowed_slot_classes: frozenset[SlotClass]
    country_keyed: str = "ISO_DIRECT"


@dataclass(frozen=True)
class GateAVerdict:
    """Deterministic outcome of Validator Gate A (Authority Tier, Domain & Slot-Class check)."""

    passed: bool
    normalized_host: str
    source_id: str | None = None
    tier: AuthorityTier | None = None
    lens: JurisdictionLens | None = None
    failure_code: GateAFailureCode | None = None
