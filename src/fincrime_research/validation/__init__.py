"""4-Gate Validation Engine and Interlocked Markdown Table Compiler (`UD-001`, `UD-002`, Milestone M5)."""

from fincrime_research.validation.compiler import (
    EvidenceLedgerRow,
    RejectionAuditRow,
    ResolvedSectionDeliverable,
    SectionDeliverableCompiler,
    SectionMatrixRow,
    are_claims_contradictory,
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
    "CandidateClaim",
    "EXPLICIT_ABSENCE_RE",
    "EvidenceLedgerRow",
    "FourGateValidationResult",
    "FourGateValidator",
    "GateDEntailmentJudge",
    "GateDResult",
    "LocalOpenAIGrammarJudge",
    "RejectionAuditRow",
    "ResolvedSectionDeliverable",
    "RuleBasedEntailmentGuard",
    "SectionDeliverableCompiler",
    "SectionMatrixRow",
    "ValidationFailureCode",
    "are_claims_contradictory",
    "normalize_whitespace",
]
