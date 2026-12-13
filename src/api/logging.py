"""服务日志仅写标识、状态、耗时和异常栈帧。"""

import json
import logging
import time
import traceback
from dataclasses import asdict, dataclass

_LOG = logging.getLogger("src.api")


@dataclass(frozen=True)
class LogContext:
    request_id: str | None
    subject_id: str | None
    status: str | int
    code: str | None = None
    dim: str | None = None

    def write(self, event: str, started: float, *, exception: Exception | None = None) -> None:
        """避免第三方异常文本与局部变量把输入、凭证带入日志。"""
        fields = asdict(self)
        fields["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
        fields["run_id"] = self.request_id
        if exception is not None:
            fields["exception"] = type(exception).__name__
            fields["stack"] = [
                f"{frame.filename}:{frame.lineno} {frame.name}"
                for frame in traceback.extract_tb(exception.__traceback__)
            ]
        level = logging.ERROR if exception or self.status in (500, "error") else logging.INFO
        _LOG.log(level, "%s %s", event, json.dumps(fields, ensure_ascii=False), extra=fields)
