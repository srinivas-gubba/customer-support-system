import time
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Path, Query, Request

from . import schemas as s
from .commerce import eligibility
from .commerce_repo import CommerceRepository, ORDER_COLLECTIONS
from .config import settings
from .db import engine
from .http import Page, State, app, throttle
from .security import Actor, APIError, internal, missing
from .state import StateRepository


@asynccontextmanager
async def lifespan(application):
    config = settings()
    state_db, commerce_db = engine(config.state_url), engine(config.commerce_url)
    application.state.repository = StateRepository(state_db)
    application.state.commerce = CommerceRepository(commerce_db)
    try:
        yield
    finally:
        await commerce_db.dispose()
        await state_db.dispose()


def commerce(request: Request):
    return request.app.state.commerce


Repo = Annotated[CommerceRepository, Depends(commerce)]
Key = Annotated[s.Identifier, Header(alias="Idempotency-Key")]
router = APIRouter(prefix="/api/v1", dependencies=[Depends(internal), Depends(throttle)])
operations = APIRouter(prefix="/api/v1", dependencies=[Depends(internal)])


def owner_id(actor, identifier):
    try:
        owner = s.customer_key(identifier)
    except ValueError:
        raise missing() from None
    actor.check(owner)
    return owner


@router.get("/customers/{customer_id}", response_model=s.Customer)
async def get_customer(customer_id: s.Identifier, actor: Actor, repo: Repo):
    return await repo.customer(owner_id(actor, customer_id))


@router.get("/customers/{customer_id}/orders", response_model=list[s.Order])
async def customer_orders(customer_id: s.Identifier, actor: Actor, repo: Repo, page: Page,
                          status: s.OrderStatus | None = None, sort: Literal["newest", "oldest"] = "newest"):
    return await repo.orders(owner_id(actor, customer_id), page.offset, page.limit, status, sort)


@router.get("/customers/{customer_id}/addresses", response_model=list[s.Address])
async def customer_addresses(customer_id: s.Identifier, actor: Actor, repo: Repo, page: Page):
    return await repo.addresses(owner_id(actor, customer_id), page.offset, page.limit)


async def owned_order(order_id: s.OrderId, actor: Actor, repo: Repo):
    return await repo.order(actor.customer_id, order_id)


Owned = Annotated[dict, Depends(owned_order)]


@router.get("/orders/{order_id}", response_model=s.OrderDetails)
async def get_order(order: Owned, repo: Repo):
    return dict(order, items=await repo.order_rows(order, "items"),
                shipments=await repo.order_rows(order, "tracking"),
                payments=await repo.order_rows(order, "payment"))


@router.get("/orders/{order_id}/status", response_model=s.OrderState)
async def order_status(order: Owned):
    return order


def collection(section):
    async def handler(order: Owned, repo: Repo, page: Page):
        return await repo.order_rows(order, section, page.offset, page.limit)
    return handler


for name, (_, _, schema) in ORDER_COLLECTIONS.items():
    router.add_api_route(f"/orders/{{order_id}}/{name}", collection(name), methods=["GET"],
                         response_model=list[schema], name=f"order_{name}")


@router.get("/orders/{order_id}/invoice", response_model=s.Invoice)
async def order_invoice(order: Owned, repo: Repo):
    return dict(order, items=await repo.order_rows(order, "items"))


@router.get("/orders/{order_id}/delivery-estimate", response_model=s.Delivery)
async def delivery_estimate(order: Owned, repo: Repo, page: Page):
    return dict(order, shipments=await repo.order_rows(order, "tracking", page.offset, page.limit))


def eligibility_handler(action):
    async def check(order: Owned, repo: Repo):
        return await eligibility(repo, order, action)
    return check


actions = {"refunds": "refund", "returns": "return", "cancellation": "cancellation"}
for action, label in actions.items():
    router.add_api_route(f"/orders/{{order_id}}/{label}-eligibility", eligibility_handler(action),
                         methods=["GET"], response_model=s.Eligibility, name=f"{label}_eligibility")


@router.get("/products/{product_id}", response_model=s.Product)
async def get_product(product_id: Annotated[int, Path(gt=0, le=2147483647)], repo: Repo):
    return await repo.product(product_id)


@router.get("/products", response_model=list[s.Product])
async def list_products(repo: Repo, page: Page, q: Annotated[str | None, Query(max_length=100)] = None):
    return await repo.products(page.offset, page.limit, q)


@router.get("/tickets/{ticket_id}", response_model=s.Ticket)
async def get_ticket(ticket_id: s.Identifier, actor: Actor, state: State, repo: Repo):
    return await state.ticket(actor.customer_id, ticket_id) or await repo.ticket(actor.customer_id, ticket_id)


@router.post("/tickets", response_model=s.Ticket, status_code=201)
async def create_ticket(body: s.TicketInput, key: Key, request: Request, actor: Actor, state: State, repo: Repo):
    await repo.customer(actor.customer_id)
    order = await repo.order(actor.customer_id, body.order_id) if body.order_id else None
    return await state.queue(actor.customer_id, "ticket", key, order["order_number"] if order else None,
                             body.subject, request.state.request_id)


def action_handler(action, label):
    async def request_action(order: Owned, key: Key, request: Request, actor: Actor, state: State, repo: Repo):
        number = order["order_number"]
        confirmation = await state.confirmation(actor.customer_id, key)
        if (confirmation["action"], confirmation["order_number"]) != (action, number) or confirmation["approved_at"] is None:
            raise missing()
        subject = f"Customer requested {label} for {number}"
        previous = await state.replay(actor.customer_id, action, key, number, subject)
        if previous:
            return previous
        if confirmation["expires_at"] <= int(time.time()):
            raise APIError(409, "confirmation_expired", "Ask for a new confirmation")
        customer = await repo.customer(actor.customer_id)
        if customer["status"] != "active":
            raise APIError(409, "account_unavailable", "Support must review this account before proceeding")
        decision = await eligibility(repo, order, action)
        if not decision.eligible:
            raise APIError(409, "ineligible", "The order requires a new eligibility check or support review")
        return await state.queue(actor.customer_id, action, key, number, subject, request.state.request_id)
    return request_action


for action, label in actions.items():
    router.add_api_route(f"/orders/{{order_id}}/{action}", action_handler(action, label),
                         methods=["POST"], response_model=s.Ticket, status_code=202, name=f"request_{label}")


@operations.get("/health", response_model=s.Health)
async def health(repo: Repo, state: State):
    return s.Health(status="ok", dependencies={"commerce": await repo.healthy(), "state": await state.healthy()})


application = app("Support Tools", lifespan)
application.include_router(router)
application.include_router(operations)
