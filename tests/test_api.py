import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import jwt
import pytest
import pytest_asyncio

from support.agent_api import application as agent
from support.bootstrap import initialize_state
from support.config import settings
from support.tool_api import application as tools


def auth(customer_id, tool=False):
    config = settings()
    token = jwt.encode(
        {"sub": str(customer_id), "iss": config.jwt_issuer, "aud": config.jwt_audience,
         "exp": datetime.now(timezone.utc) + timedelta(minutes=10)},
        config.jwt_secret.get_secret_value(), algorithm="HS256",
    )
    headers = {"Authorization": f"Bearer {token}"}
    if tool:
        headers["X-Tool-Key"] = config.tool_secret.get_secret_value()
    return headers


@pytest_asyncio.fixture
async def clients(monkeypatch, tmp_path):
    monkeypatch.setenv("JWT_SECRET", "x" * 40)
    monkeypatch.setenv("TOOL_SECRET", "y" * 40)
    monkeypatch.setenv("STATE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'state.db').as_posix()}")
    settings.cache_clear()
    await initialize_state(settings().state_url)
    async with tools.router.lifespan_context(tools), agent.router.lifespan_context(agent):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=tools), base_url="http://tools") as tc:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=agent), base_url="http://agent") as ac:
                agent.state.tools.client = tc
                yield ac, tc
    settings.cache_clear()


@pytest.mark.asyncio
async def test_internal_auth_and_owner(clients):
    _, tools_client = clients
    path = "/api/v1/orders/ORD-100001/payment"
    assert (await tools_client.get(path, headers=auth(1))).status_code == 404
    assert (await tools_client.get(path, headers=auth(2, tool=True))).status_code == 404
    response = await tools_client.get(path, headers=auth(1, tool=True))
    assert response.status_code == 200
    assert response.json()[0]["txn_type"] in {"capture", "authorization"}
    assert "processor_ref" not in response.text
    assert response.headers["X-Request-ID"]


@pytest.mark.asyncio
async def test_business_endpoint_contracts(clients):
    _, client = clients
    headers = auth(1, tool=True)
    order = "/orders/ORD-100001"
    paths = [
        "/customers/1", "/customers/1/addresses",
        "/customers/1/orders?status=delivered&sort=oldest&limit=1",
        "/products?limit=1", "/products/1", order,
        *(f"{order}/{name}" for name in (
            "status", "tracking", "items", "payment", "history", "refund-eligibility",
            "return-eligibility", "cancellation-eligibility", "refunds", "returns", "invoice",
            "delivery-estimate",
        )),
    ]
    for path in paths:
        response = await client.get("/api/v1" + path, headers=headers)
        assert response.status_code == 200, (path, response.text)

    ticket_headers = {**headers, "Idempotency-Key": "report-1"}
    ticket = await client.post("/api/v1/tickets", headers=ticket_headers,
                               json={"subject": "Report an item discrepancy", "order_id": "ORD-100001"})
    assert ticket.status_code == 201, ticket.text
    ticket_path = f"/api/v1/tickets/{ticket.json()['ticket_id']}"
    assert (await client.get(ticket_path, headers=headers)).json() == ticket.json()
    assert (await client.get(ticket_path, headers=auth(2, tool=True))).status_code == 404
    conflict = await client.post("/api/v1/tickets", headers=ticket_headers, json={"subject": "Different ticket"})
    assert conflict.status_code == 409


async def chat(client, message, owner=1, session_id=None):
    return await client.post("/api/v1/agent/chat", headers=auth(owner),
                             json={"customer_id": str(owner), "session_id": session_id, "message": message})


@pytest.mark.asyncio
async def test_policy_order_and_observability(clients):
    client, _ = clients
    health = await client.get("/api/v1/agent/health")
    assert health.status_code == 200, health.text
    policy = await chat(client, "What is your refund policy?")
    assert policy.status_code == 200, policy.text
    policy = policy.json()
    assert policy["citations"] and policy["confirmation"] is None
    response = await chat(client, "Where is my latest order?", session_id=policy["session_id"])
    assert response.status_code == 200, response.text
    data = response.json()
    assert "ORD-" in data["answer"]
    run_path = f"/api/v1/agent/runs/{data['run_id']}"
    assert (await client.get(run_path, headers=auth(2))).status_code == 404
    result = await client.get(run_path + "/tools", headers=auth(1))
    assert [step["name"] for step in result.json()] == ["get_customer_orders", "get_tracking"]
    assert "tracking_number" not in result.text
    transcript = await client.get(f"/api/v1/agent/sessions/{data['session_id']}/messages", headers=auth(1))
    assert [item["role"] for item in transcript.json()] == ["customer", "assistant", "customer", "assistant"]
    check = await chat(client, "Can I get a refund for order ORD-100001?")
    assert check.status_code == 200, check.text
    assert check.json()["confirmation"] is None
    assert any(c["policy_id"] == "REF-001" for c in check.json()["citations"])


@pytest.mark.asyncio
async def test_confirmation_and_idempotency(clients):
    client, tools_client = clients
    inquiry = await chat(client, "Can I cancel my order ORD-100005?", owner=5)
    assert inquiry.status_code == 200, inquiry.text
    assert inquiry.json()["confirmation"] is None
    request = await chat(client, "I want to cancel order ORD-100005", owner=5)
    assert request.status_code == 200, request.text
    data = request.json()
    confirmation = data["confirmation"]
    key = confirmation["confirmation_id"]
    internal = "/api/v1/orders/ORD-100005/cancellation"
    assert (await tools_client.post(internal, headers={**auth(5, True), "Idempotency-Key": "unknown"})).status_code == 404
    assert (await tools_client.post(internal, headers={**auth(5, True), "Idempotency-Key": key})).status_code == 404
    path = f"/api/v1/agent/sessions/{data['session_id']}/confirmations/{key}"
    assert (await client.post(path, json={"confirmed": True}, headers=auth(2))).status_code == 404
    assert (await client.post(path, json={"confirmed": 1}, headers=auth(5))).status_code == 422
    first, second = await asyncio.gather(*(
        client.post(path, json={"confirmed": True}, headers=auth(5)) for _ in range(2)
    ))
    assert first.status_code == 202, first.text
    assert second.status_code == 202, second.text
    assert first.json() == second.json()
    assert first.json()["status"] == "requested"
    # Fulfillment remains authoritative while a support request is pending.
    order = await tools_client.get("/api/v1/orders/ORD-100005/status", headers=auth(5, True))
    assert order.json()["status"] == "processing"
