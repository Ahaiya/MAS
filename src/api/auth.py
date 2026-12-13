"""业务平台令牌校验。"""

import hmac

from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import SecretStr
from starlette.requests import HTTPConnection


class RequireToken(HTTPBearer):
    """在请求体解析前执行鉴权，路由依赖复用校验结果并向 OpenAPI 声明凭证。"""

    def __init__(self, token: SecretStr) -> None:
        super().__init__(scheme_name="HTTPBearer")
        self.token = token

    async def __call__(self, request: HTTPConnection) -> HTTPAuthorizationCredentials | None:
        if getattr(request.state, "authenticated", False):
            return None
        credentials = await super().__call__(request)
        if credentials is None or not hmac.compare_digest(
            credentials.credentials.encode(), self.token.get_secret_value().encode()
        ):
            raise HTTPException(401, headers={"WWW-Authenticate": "Bearer"})
        request.state.authenticated = True
        return credentials
