import hmac
from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import settings
from .schemas import customer_key


class APIError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


def missing():
    return APIError(404, "not_found", "Resource not found")


@dataclass(frozen=True)
class Principal:
    customer_id: int
    token: str

    def check(self, customer_id: int):
        if self.customer_id != customer_id:
            raise missing()


def principal(request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None,
                                     Depends(HTTPBearer(auto_error=False))]) -> Principal:
    config = settings()
    try:
        if credentials is None:
            raise ValueError()
        claims = jwt.decode(
            credentials.credentials, config.jwt_secret.get_secret_value(), algorithms=["HS256"],
            issuer=config.jwt_issuer, audience=config.jwt_audience,
            options={"require": ["sub", "iss", "aud", "exp"]},
        )
        customer_id = customer_key(claims["sub"])
        request.state.customer_id = customer_id
        return Principal(customer_id, credentials.credentials)
    except (jwt.InvalidTokenError, ValueError):
        raise APIError(401, "unauthenticated", "A valid customer token is required") from None


def internal(x_tool_key: Annotated[str, Header()] = ""):
    expected = settings().tool_secret.get_secret_value().encode()
    if not hmac.compare_digest(x_tool_key.encode(), expected):
        raise missing()


Actor = Annotated[Principal, Depends(principal)]
