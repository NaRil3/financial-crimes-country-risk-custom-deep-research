"""Core Audit Spine, Authority Ledger, and Harvester Escalation domain primitives."""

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


class ProvenanceRelation(str, Enum):
    """Typed directed edges in the Audit Spine provenance graph (`docs/architecture.md` §2.4)."""

    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    SUPERSEDES = "supersedes"
    VOUCHES_AUTHORITY = "vouches_authority"
    CITES_UPSTREAM = "cites_upstream"


class LlmExecutionMode(str, Enum):
    """Local small-LLM execution mode (`UD-006`, `UD-024`, Milestone M11)."""

    OFFLINE = "offline"
    JUDGE_ONLY = "judge-only"
    EXTRACT_AND_JUDGE = "extract-and-judge"


@dataclass(frozen=True)
class ProvenanceEdge:
    """Audit Spine directed edge linking corroborating, contradicting, or superseding evidence."""

    slot_id: str
    from_evidence_id: str
    relation: ProvenanceRelation
    to_evidence_id: str
    detail: str


@dataclass(frozen=True)
class InferenceNode:
    """
    Audit Spine multi-source synthesis node (`docs/architecture.md` §2.4):
    `InferenceNode([Claim A, Claim B] -> Derived Verdict / Claim C)`.
    """

    inference_id: str
    slot_id: str
    input_evidence_ids: tuple[str, ...]
    derived_verdict: SlotVerdict
    derived_claim: str
    rationale: str


class GateAFailureCode(str, Enum):
    UNRANKED_DOMAIN = "TIER_VIOLATION_UNRANKED_DOMAIN"
    TIER_INSUFFICIENT = "TIER_VIOLATION_INSUFFICIENT_RANK"
    SLOT_CLASS_DISALLOWED = "CLASS_MISMATCH"


class NonReadableReason(str, Enum):
    """Deterministic classification when single-pass machine harvesting fails (UD-012)."""

    ROBOTS_DISALLOWED = "ROBOTS_DISALLOWED"
    HTTP_403_OR_WAF = "HTTP_403_OR_WAF"
    HTTP_ERROR = "HTTP_ERROR"
    SPA_NON_XML_RESPONSE = "SPA_NON_XML_RESPONSE"
    SPA_SHELL_ONLY_SITEMAP = "SPA_SHELL_ONLY_SITEMAP"
    NO_MACHINE_SITEMAP = "NO_MACHINE_SITEMAP"
    XML_PARSE_ERROR = "XML_PARSE_ERROR"
    TRANSPORT_OR_TLS_ERROR = "TRANSPORT_OR_TLS_ERROR"
    MISSING_OR_INVALID_ROSTER_URL = "MISSING_OR_INVALID_ROSTER_URL"


class CountryAuthorityRole(str, Enum):
    """Domestic regulatory roles seeded into `country_authorities` (Milestone M2)."""

    NATIONAL_FIU = "NATIONAL_FIU"
    CENTRAL_BANK = "CENTRAL_BANK"
    SECURITIES_VASP_REGULATOR = "SECURITIES_VASP_REGULATOR"
    UBO_COMPANY_REGISTRY = "UBO_COMPANY_REGISTRY"


class EscalationRoute(str, Enum):
    """Next-step inventory channel for non-machine-readable domains (UD-012, LD-008)."""

    CHROMIUM_HEADLESS = "CHROMIUM_HEADLESS"
    CHROMIUM_OR_HUMAN = "CHROMIUM_OR_HUMAN"
    HUMAN_INVENTORY = "HUMAN_INVENTORY"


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
    url_path_filter_regex: str | None = None


@dataclass(frozen=True)
class GateAVerdict:
    """Deterministic outcome of Validator Gate A (Authority Tier, Domain & Slot-Class check)."""

    passed: bool
    normalized_host: str
    source_id: str | None = None
    tier: AuthorityTier | None = None
    lens: JurisdictionLens | None = None
    failure_code: GateAFailureCode | None = None


@dataclass(frozen=True)
class CatalogUrlEntry:
    """Machine-harvested URL indexed in `ledger_url_catalog`."""

    url: str
    source_id: str
    primary_iso: str | None
    jurisdictions: tuple[str, ...]
    detected_year: int | None
    lastmod: str | None
    content_type: str = "HTML"


@dataclass(frozen=True)
class ManualInventoryItem:
    """Escalation queue entry for non-machine-readable sites (UD-012)."""

    source_id: str
    domain: str
    target_url: str
    reason_code: NonReadableReason
    escalation_route: EscalationRoute
    detail: str
    logged_at: str
    http_status: int | None = None
    resolved: bool = False


@dataclass(frozen=True)
class CountryAuthorityRecord:
    """Seeded domestic regulator or FIU keyed by `jurisdiction_iso` (Milestone M2)."""

    authority_id: str
    jurisdiction_iso: str
    role: CountryAuthorityRole
    agency_name: str
    domain: str
    homepage_url: str
    tier: AuthorityTier = AuthorityTier.T1_STATUTORY_SUPRANATIONAL
    vouched_by_source_id: str | None = None
    vouched_evidence_ref: str | None = None
    status_note: str | None = None
