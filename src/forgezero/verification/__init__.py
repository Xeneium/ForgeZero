"""Phase 7 independent acceptance-test generation and exact-commit verification."""

from forgezero.verification.models import (
    CheckResultSummary,
    DefectItem,
    DefectReport,
    DefectSeverity,
    GeneratedAcceptanceSuite,
    GeneratedTestDraft,
    VerificationStatus,
    VerificationVerdict,
)
from forgezero.verification.test_generator import (
    SENTINEL_TEST_GEN_SYSTEM_PROMPT,
    SentinelTestGenerator,
    TestGenerationError,
    validate_generated_test_code,
)
from forgezero.verification.verifier import SentinelVerifier, build_verification_handoff

__all__ = [
    "CheckResultSummary",
    "DefectItem",
    "DefectReport",
    "DefectSeverity",
    "GeneratedAcceptanceSuite",
    "GeneratedTestDraft",
    "SENTINEL_TEST_GEN_SYSTEM_PROMPT",
    "SentinelTestGenerator",
    "SentinelVerifier",
    "TestGenerationError",
    "VerificationStatus",
    "VerificationVerdict",
    "build_verification_handoff",
    "validate_generated_test_code",
]
