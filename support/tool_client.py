import time
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote

import httpx
from pydantic import TypeAdapter, ValidationError

from . import schemas as s
from .security import APIError


@dataclass(frozen=True)
class Tool:
    description: str
    path: str
    output: TypeAdapter
    input_kind: Literal["customer", "order", "product", "ticket"] = "order"
    method: Literal["GET", "POST"] = "GET"


def tool(description, path, output, input_kind="order", method="GET"):
    return Tool(description, path, TypeAdapter(output), input_kind, method)


TOOLS = {
    "get_customer_orders": tool("List orders for the authenticated customer", "/customers/{id}/orders",
                                list[s.Order], "customer"),
    "get_customer": tool("Get account profile", "/customers/{id}", s.Customer, "customer"),
    "get_addresses": tool("Get saved customer addresses", "/customers/{id}/addresses", list[s.Address], "customer"),
    "get_order": tool("Get order totals, items, shipments and payment events", "/orders/{id}", s.OrderDetails),
    "get_status": tool("Get current order status", "/orders/{id}/status", s.OrderState),
    "get_tracking": tool("Get tracking and shipment estimates", "/orders/{id}/tracking", list[s.Shipment]),
    "get_delivery": tool("Get the checkout estimate and shipment estimates",
                         "/orders/{id}/delivery-estimate", s.Delivery),
    "get_items": tool("List order items", "/orders/{id}/items", list[s.Item]),
    "get_history": tool("List order status changes", "/orders/{id}/history", list[s.History]),
    "get_payment": tool("Get masked payment events", "/orders/{id}/payment", list[s.Payment]),
    "get_invoice": tool("Get invoice summary", "/orders/{id}/invoice", s.Invoice),
    "get_refunds": tool("List recorded refunds", "/orders/{id}/refunds", list[s.Refund]),
    "get_returns": tool("List recorded returns", "/orders/{id}/returns", list[s.Return]),
    "get_product": tool("Get public product details by product number", "/products/{id}", s.Product, "product"),
    "list_products": tool("List active catalog products", "/products", list[s.Product], "product"),
    "get_ticket": tool("Get customer-owned support ticket status", "/tickets/{id}", s.Ticket, "ticket"),
    "create_ticket": tool("Create a confirmed support ticket", "/tickets", s.Ticket, "ticket", "POST"),
}
for action, label in (("refunds", "refund"), ("returns", "return"), ("cancellation", "cancellation")):
    TOOLS[f"check_{action}"] = tool(f"Check {label} eligibility", f"/orders/{{id}}/{label}-eligibility", s.Eligibility)
    TOOLS[f"request_{action}"] = tool(f"Queue a confirmed {label} request", f"/orders/{{id}}/{action}",
                                      s.Ticket, method="POST")

INPUTS = {"customer": TypeAdapter(s.Identifier), "order": TypeAdapter(s.OrderId),
          "product": TypeAdapter(int), "ticket": TypeAdapter(s.Identifier)}


class ToolClient:
    def __init__(self, client, secret):
        self.client = client
        self.secret = secret
        self.failures = 0
        self.open_until = 0.0

    async def healthy(self):
        response = await self.client.get("/api/v1/health", headers={"X-Tool-Key": self.secret})
        return response.is_success

    async def invoke(self, name, actor, request_id, identifier=None, *, params=None, body=None, key=None):
        spec = TOOLS[name]
        if spec.input_kind == "customer":
            identifier = str(actor.customer_id)
        path = spec.path
        if "{id}" in path:
            identifier = INPUTS[spec.input_kind].validate_python(identifier)
            path = path.format(id=quote(str(identifier), safe=""))
        if self.open_until > time.monotonic():
            raise APIError(503, "tools_unavailable", "Commerce tools are temporarily unavailable")
        headers = {"X-Tool-Key": self.secret, "Authorization": f"Bearer {actor.token}", "X-Request-ID": request_id}
        if key:
            headers["Idempotency-Key"] = key
        attempts = 2 if spec.method == "GET" else 1
        for attempt in range(attempts):
            try:
                response = await self.client.request(spec.method, "/api/v1" + path, headers=headers, params=params,
                                                     json=body.model_dump() if body else None)
                if response.status_code < 500:
                    break
            except httpx.TransportError:
                pass
            if attempt + 1 == attempts:
                self.failures += 1
                if self.failures >= 3:
                    self.open_until = time.monotonic() + 15
                raise APIError(503, "tools_unavailable", "Commerce tools are temporarily unavailable") from None

        self.failures = 0
        if not response.is_success:
            if response.status_code in (401, 404, 409, 429):
                error = s.ErrorResponse.model_validate(response.json()).error
                raise APIError(response.status_code, error.code, error.message)
            raise APIError(503, "tools_unavailable", "Commerce tools returned an unexpected response")
        try:
            return spec.output.validate_json(response.content)
        except ValidationError:
            raise APIError(503, "tools_unavailable", "Commerce tools returned unexpected data") from None
