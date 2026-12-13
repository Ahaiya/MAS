"""HTTP 服务进程配置。"""

from pathlib import Path

from pydantic import Field, PositiveFloat, PositiveInt, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict, SettingsError

from src.contracts.errors import EngineConfigError


class ApiSettings(BaseSettings):
    """从 MAS_API_* 环境变量加载服务配置。"""

    model_config = SettingsConfigDict(
        env_prefix="MAS_API_", frozen=True, allow_inf_nan=False, hide_input_in_errors=True
    )

    configs_root: Path = Path("configs")
    default_task: str = "experiment"
    auth_token: SecretStr | None = None
    allow_anonymous: bool = False

    host: str = Field(default="0.0.0.0", min_length=1)
    port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: tuple[str, ...] = ()
    max_active_jobs: PositiveInt = 50
    max_retained_jobs: PositiveInt = 500
    job_ttl_seconds: PositiveFloat = 3600
    max_request_bytes: PositiveInt = 2097152
    default_timeout_seconds: PositiveFloat = 300.0
    max_timeout_seconds: PositiveFloat = 600.0

    @classmethod
    def from_env(cls) -> "ApiSettings":
        """加载环境配置，报告字段名，不输出环境变量值。"""
        try:
            return cls()
        except SettingsError as exc:
            # 当前仅来源列表需要从 JSON 字符串解码。
            raise EngineConfigError("环境变量 MAS_API_CORS_ORIGINS 应为 JSON 字符串数组。") from exc
        except ValidationError as exc:
            problems = []
            for issue in exc.errors(include_input=False):
                name = str(issue["loc"][0]).upper()
                problems.append(f"MAS_API_{name} 配置无效（{issue['msg']}）")
            raise EngineConfigError("环境变量校验失败：" + "；".join(problems)) from exc

    def validate_startup(self) -> None:
        """没有有效令牌时，只有显式开启匿名模式才允许启动。"""
        if self.default_timeout_seconds > self.max_timeout_seconds:
            raise EngineConfigError(
                "环境变量 MAS_API_DEFAULT_TIMEOUT_SECONDS 超过 MAS_API_MAX_TIMEOUT_SECONDS。"
            )
        token = self.auth_token.get_secret_value() if self.auth_token else ""
        if not token.strip() and not self.allow_anonymous:
            raise EngineConfigError("环境变量 MAS_API_AUTH_TOKEN 未配置，拒绝匿名启动。")
        if token and (not token.isascii() or not token.isprintable() or " " in token):
            raise EngineConfigError("环境变量 MAS_API_AUTH_TOKEN 必须是无空格的可见 ASCII 字符。")
