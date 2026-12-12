"""MAS 领域异常体系：所有业务与配置异常统一继承 `MasError` 并带稳定错误码。

放在 `src/contracts/`（分层最底层），让 `policies`、`agents`、`config`、
`engine_config`、`engine`、`cli` 都能导入而不违反 import-linter 分层约束。
`src/providers/` 不知道领域概念，其抛出的基础设施异常由调用方在边界包装成
对应的 `MasError` 子类。
"""

from __future__ import annotations

from enum import StrEnum
from typing import ClassVar


class ErrorCode(StrEnum):
    """稳定的领域错误码，供 CLI 与后续 API 对外暴露。"""

    CONFIG_INVALID = "CONFIG_INVALID"
    ENGINE_CONFIG_INVALID = "ENGINE_CONFIG_INVALID"
    STRUCTURED_OUTPUT_INVALID = "STRUCTURED_OUTPUT_INVALID"
    EVIDENCE_OUT_OF_BOUNDS = "EVIDENCE_OUT_OF_BOUNDS"
    ADJUDICATION_ERROR = "ADJUDICATION_ERROR"
    EVALUATION_ERROR = "EVALUATION_ERROR"
    CANCELLED = "CANCELLED"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"
    INPUT_REJECTED = "INPUT_REJECTED"


class MasError(Exception):
    """MAS 领域异常基类，始终携带稳定错误码 `code`。"""

    default_code: ClassVar[ErrorCode] = ErrorCode.EVALUATION_ERROR

    def __init__(self, message: str, *, code: ErrorCode | None = None) -> None:
        super().__init__(message)
        self.code: ErrorCode = code if code is not None else self.default_code


class ConfigCompileError(MasError):
    """量规、仲裁策略、评阅指引或提示词等配置加载/校验失败。"""

    default_code: ClassVar[ErrorCode] = ErrorCode.CONFIG_INVALID


class EngineConfigError(MasError):
    """`model_config.yaml`、密钥或 Engine 装配错误。"""

    default_code: ClassVar[ErrorCode] = ErrorCode.ENGINE_CONFIG_INVALID


class EvaluationError(MasError):
    """评价执行过程中的领域错误。"""

    default_code: ClassVar[ErrorCode] = ErrorCode.EVALUATION_ERROR


class StructuredOutputError(EvaluationError):
    """模型没有按要求返回结构化结果。"""

    default_code: ClassVar[ErrorCode] = ErrorCode.STRUCTURED_OUTPUT_INVALID


class EvidenceOutOfBoundsError(EvaluationError):
    """模型引用了未展示给它的单元编号（越界证据引用）。"""

    default_code: ClassVar[ErrorCode] = ErrorCode.EVIDENCE_OUT_OF_BOUNDS


class AdjudicationError(EvaluationError):
    """仲裁阶段失败（缺少 rater_3、未引用证据等）。"""

    default_code: ClassVar[ErrorCode] = ErrorCode.ADJUDICATION_ERROR


class EvaluationCancelledError(MasError):
    """调用方通过 `CancelToken` 主动取消了本次评价。"""

    default_code: ClassVar[ErrorCode] = ErrorCode.CANCELLED


class DeadlineExceededError(MasError):
    """本次评价超过了调用方设置的整体截止时间。"""

    default_code: ClassVar[ErrorCode] = ErrorCode.DEADLINE_EXCEEDED


class InputRejectedError(MasError):
    """输入数据包未通过准入检查（为空、单元数超限或估算 token 数超过上下文预算）。"""

    default_code: ClassVar[ErrorCode] = ErrorCode.INPUT_REJECTED
