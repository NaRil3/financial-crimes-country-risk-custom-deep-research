"""4-Gate Validation Engine and Interlocked Markdown Table Compiler (`UD-001`, `UD-002`, Milestone M5)."""

from fincrime_research.validation.compiler import (
    EvidenceLedgerRow,
    RejectionAuditRow,
    ResolvedSectionDeliverable,
    SectionDeliverableCompiler,
    SectionMatrixRow,
)
from fincrime_research.validation.gates import (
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
    "normalize_whitespace",
]
