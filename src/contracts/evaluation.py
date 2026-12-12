"""评价请求与结果契约：Engine 进程级接口的输入与输出边界模型。

`EvaluationRequest` 承载单次评价所需的全部业务上下文（数据包、量规、可选评阅指引与
目标二级指标列表），让 `Engine` 本身不绑定任何具体任务；`EvaluationResult` 汇总该次
评价产出的全部 `DimEvaluation`，评价过程不写盘。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from src.contracts.configuration import Guidance
from src.contracts.package import DataPackage
from src.contracts.reports import FeedbackReport, RaterChainsReport
from src.contracts.rubric import Rubric
from src.contracts.trace import RunTrace


class EvaluationRequest(BaseModel):
    """一次评价请求的完整输入。"""

    model_config = ConfigDict(frozen=True)

    package: DataPackage
    rubric: Rubric
    guidance: Guidance = Field(default_factory=Guidance)
    dims: list[str] | None = None


class DimEvaluation(BaseModel):
    """一次二级指标评价的完整产物（同时也是落盘到 dim 层的三份 JSON 的内容）。"""

    model_config = ConfigDict(frozen=True)

    dim_id: str
    feedback_report: FeedbackReport
    rater_chains_report: RaterChainsReport
    run_trace: RunTrace


class EvaluationResult(BaseModel):
    """一次评价请求的完整输出。"""

    model_config = ConfigDict(frozen=True)

    package_id: str
    rubric_id: str
    dims: dict[str, DimEvaluation]
