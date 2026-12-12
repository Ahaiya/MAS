from src.contracts.errors import (
    AdjudicationError,
    ConfigCompileError,
    EngineConfigError,
    ErrorCode,
    EvaluationError,
    EvidenceOutOfBoundsError,
    MasError,
    StructuredOutputError,
)


def test_every_domain_error_inherits_mas_error_with_code() -> None:
    cases = [
        (ConfigCompileError("bad config"), ErrorCode.CONFIG_INVALID),
        (EngineConfigError("bad model"), ErrorCode.ENGINE_CONFIG_INVALID),
        (EvaluationError("bad eval"), ErrorCode.EVALUATION_ERROR),
        (StructuredOutputError("bad json"), ErrorCode.STRUCTURED_OUTPUT_INVALID),
        (EvidenceOutOfBoundsError("bad id"), ErrorCode.EVIDENCE_OUT_OF_BOUNDS),
        (AdjudicationError("no rater_3"), ErrorCode.ADJUDICATION_ERROR),
    ]
    for exc, expected_code in cases:
        assert isinstance(exc, MasError)
        assert exc.code is expected_code
        assert str(exc)


def test_mas_error_allows_explicit_code_override() -> None:
    exc = MasError("custom", code=ErrorCode.CONFIG_INVALID)

    assert exc.code is ErrorCode.CONFIG_INVALID
    assert str(exc) == "custom"
