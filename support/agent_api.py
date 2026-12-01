import asyncio
import time
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from langsmith import tracing_context

from . import schemas as s
from .agent import SupportAgent
from .config import settings
from .db import engine
from .http import Page, State, app, log, throttle
from .knowledge import Knowledge
from .security import APIError, Actor
from .state import StateRepository
from .tool_client import ToolClient


@asynccontextmanager
async def lifespan(application):
    config = settings()
    knowledge = Knowledge(config.knowledge_path, config.shop_name)
    db = engine(config.state_url)
    try:
        async with httpx.AsyncClient(base_url=config.tool_url, timeout=httpx.Timeout(3.0, connect=1.0),
                                     limits=httpx.Limits(max_connections=40), trust_env=False) as client:
            state = StateRepository(db)
            tools = ToolClient(client, config.tool_secret.get_secret_value())
            application.state.repository = state
            application.state.tools = tools
            application.state.agent = SupportAgent(tools, knowledge, state)
            yield
    finally:
        await db.dispose()


public = APIRouter(prefix="/api/v1/agent")
router = APIRouter(prefix="/api/v1/agent", dependencies=[Depends(throttle)])


@router.post("/chat", response_model=s.ChatOutput)
async def chat(body: s.ChatInput, request: Request, actor: Actor, state: State):
    actor.check(s.customer_key(body.customer_id))
    session_id = body.session_id or uuid4().hex
    request_id = request.state.request_id
    run_id = await state.start(actor.customer_id, session_id, body.message, request_id)
    started = time.monotonic()

    def elapsed():
        return round((time.monotonic() - started) * 1000)

    try:
        recent = await state.conversation(actor.customer_id, session_id, run_id)
        with tracing_context(enabled=False):
            async with asyncio.timeout(20):
                result = await request.app.state.agent.graph.ainvoke({
                    "actor": actor, "message": body.message, "run_id": run_id,
                    "request_id": request_id, "recent": recent,
                }, config={"recursion_limit": 10})
        confirmation = result.get("confirmation")
        response = s.ChatOutput(
            session_id=session_id, run_id=run_id, answer=result["answer"],
            citations=[article.citation for article in result.get("articles", [])], confirmation=confirmation,
        )
        await state.finish(run_id, "completed", result["intent"], elapsed(), response.answer,
                           confirmation.model_dump() if confirmation else None, result.get("order_number"))
        return response
    except (TimeoutError, APIError) as error:
        label = error.code if isinstance(error, APIError) else "timeout"
        await state.event(run_id, "error", label, "error")
        await state.finish(run_id, "failed", None, elapsed())
        if isinstance(error, APIError):
            raise
        raise APIError(504, "agent_timeout", "The support workflow timed out") from None
    except Exception:
        await state.event(run_id, "error", "internal_error", "error")
        await state.finish(run_id, "failed", None, elapsed())
        raise


@router.post("/sessions/{session_id}/confirmations/{confirmation_id}", response_model=s.Ticket, status_code=202)
async def confirm(session_id: s.Identifier, confirmation_id: s.Identifier, body: s.ConfirmationInput,
                  request: Request, actor: Actor, state: State):
    proposal = await state.confirmation(actor.customer_id, confirmation_id, session_id)
    await state.approve_confirmation(proposal)
    tools = request.app.state.tools
    order, action = proposal["order_number"], proposal["action"]
    if action == "ticket" and proposal["expires_at"] <= int(time.time()):
        raise APIError(409, "confirmation_expired", "Ask for a new confirmation")
    name = "create_ticket" if action == "ticket" else f"request_{action}"
    payload = s.TicketInput(subject="Customer reported a problem with order items", order_id=order) if action == "ticket" else None
    started = time.monotonic()
    status = "error"
    try:
        ticket = await tools.invoke(name, actor, request.state.request_id, order, body=payload, key=confirmation_id)
        status = "ok"
        return ticket
    finally:
        await state.event(proposal["run_id"], "tool", name, status, round((time.monotonic() - started) * 1000))


@router.get("/sessions/{session_id}", response_model=s.Session)
async def session(session_id: s.Identifier, actor: Actor, state: State):
    return await state.session(actor.customer_id, session_id)


@router.get("/sessions/{session_id}/messages", response_model=list[s.Message])
async def messages(session_id: s.Identifier, actor: Actor, state: State, page: Page):
    return await state.list_messages(actor.customer_id, session_id, page)


@router.get("/sessions/{session_id}/traces", response_model=list[s.Run])
async def traces(session_id: s.Identifier, actor: Actor, state: State, page: Page):
    return await state.list_runs(actor.customer_id, session_id, page)


@router.get("/runs/{run_id}", response_model=s.Run)
async def run(run_id: s.Identifier, actor: Actor, state: State):
    return await state.run(actor.customer_id, run_id)


@router.get("/runs/{run_id}/steps", response_model=list[s.Step])
async def steps(run_id: s.Identifier, actor: Actor, state: State, page: Page):
    return await state.list_steps(actor.customer_id, run_id, page, False)


@router.get("/runs/{run_id}/tools", response_model=list[s.Step])
async def tools(run_id: s.Identifier, actor: Actor, state: State, page: Page):
    return await state.list_steps(actor.customer_id, run_id, page, True)


async def ready(name, check):
    try:
        async with asyncio.timeout(3):
            return await check()
    except Exception as error:
        log.warning("dependency_unavailable name=%s exception_type=%s", name, type(error).__name__)
        return False


@public.get("/health", response_model=s.Health,
            responses={503: {"model": s.Health, "description": "A dependency is unavailable"}})
async def health(request: Request, state: State):
    db_ok, tools_ok = await asyncio.gather(ready("state", state.healthy),
                                           ready("tools", request.app.state.tools.healthy))
    report = s.Health(status="ok" if db_ok and tools_ok else "degraded",
                      dependencies={"state": db_ok, "tools": tools_ok, "knowledge": True})
    if report.status == "degraded":
        return JSONResponse(report.model_dump(), status_code=503)
    return report


application = app("Customer Support", lifespan)
application.include_router(public)
application.include_router(router)
