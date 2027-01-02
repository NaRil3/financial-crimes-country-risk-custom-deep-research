"""4-Gate Validation Engine and Interlocked Markdown Table Compiler (`UD-001`, `UD-002`, Milestone M5)."""

from fincrime_research.validation.audit_spine import (
    AuditRunRecord,
    AuditSpineStore,
    PersistedAtomicClaim,
)
from fincrime_research.validation.compiler import (
    DossierProvenanceEdge,
    DossierRejectionAuditRow,
    EvidenceLedgerRow,
    RejectionAuditRow,
    ResolvedCountryDossierDeliverable,
    ResolvedSectionDeliverable,
    SectionDeliverableCompiler,
    SectionMatrixRow,
    SectionRollupRow,
    are_claims_contradictory,
    compile_country_dossier,
)
from fincrime_research.validation.gates import (
    EXPLICIT_ABSENCE_RE,
    CandidateClaim,
    FourGateValidationResult,
    FourGateValidator,
    GateDEntailmentJudge,
    GateDResult,
    LocalOpenAIGrammarJudge,
    RuleBasedEntailmentGuard,
    ValidationFailureCode,
    normalize_whitespace,
)

__all__ = [
    "AuditRunRecord",
    "AuditSpineStore",
    "CandidateClaim",
    "DossierProvenanceEdge",
    "DossierRejectionAuditRow",
    "EXPLICIT_ABSENCE_RE",
    "EvidenceLedgerRow",
    "FourGateValidationResult",
    "FourGateValidator",
    "GateDEntailmentJudge",
    "GateDResult",
    "LocalOpenAIGrammarJudge",
    "PersistedAtomicClaim",
    "RejectionAuditRow",
    "ResolvedCountryDossierDeliverable",
    "ResolvedSectionDeliverable",
    "RuleBasedEntailmentGuard",
    "SectionDeliverableCompiler",
    "SectionMatrixRow",
    "SectionRollupRow",
    "ValidationFailureCode",
    "are_claims_contradictory",
    "compile_country_dossier",
    "normalize_whitespace",
]
