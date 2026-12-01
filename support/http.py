import json
import logging
import re
import time
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from .config import settings
from .schemas import ErrorResponse
from .security import APIError, Actor

log = logging.getLogger("uvicorn.error")
ERRORS = {status: {"model": ErrorResponse} for status in (401, 404, 409, 422, 429, 500, 503, 504)}


class Pagination:
    def __init__(self, offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
                 limit: Annotated[int, Query(ge=1, le=100)] = 20):
        self.offset, self.limit = offset, limit


Page = Annotated[Pagination, Depends()]


def repository(request: Request):
    return request.app.state.repository


State = Annotated[object, Depends(repository)]


async def throttle(request: Request, actor: Actor, state: State):
    await state.rate(f"{request.app.title}:{actor.customer_id}", settings().requests_per_minute)


def app(title, lifespan):
    application = FastAPI(title=title, lifespan=lifespan, responses=ERRORS)

    @application.middleware("http")
    async def correlate(request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        request.state.request_id = incoming if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", incoming) else uuid4().hex
        begin = time.monotonic()
        try:
            response = await call_next(request)
        except Exception as error:
            log.error("request_failed request_id=%s exception_type=%s",
                      request.state.request_id, type(error).__name__)
            response = failure(request, 500, "internal_error", "The request could not be completed")
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        route = request.scope.get("route")
        log.info("%s", json.dumps({
            "event": "http_request", "request_id": request.state.request_id, "method": request.method,
            "route": getattr(route, "path", "unmatched"), "status": response.status_code,
            "duration_ms": round((time.monotonic() - begin) * 1000),
            "customer_id": getattr(request.state, "customer_id", None),
        }))
        return response

    def failure(request, status, code, message):
        headers = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
        if status == 429:
            headers["Retry-After"] = "60"
        return JSONResponse({"error": {"code": code, "message": message,
                                       "request_id": request.state.request_id}},
                            status_code=status, headers=headers)

    @application.exception_handler(APIError)
    async def domain_error(request, error):
        return failure(request, error.status, error.code, error.message)

    @application.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        return failure(request, 422, "validation_error", "Check the request fields and parameters")

    @application.exception_handler(HTTPException)
    async def http_error(request, error):
        return failure(request, error.status_code, "http_error", "The request could not be completed")

    return application
