from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
OrderId = Annotated[str, StringConstraints(pattern=r"^(?:[0-9]{1,10}|ORD-[0-9]{1,16})$")]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Action = Literal["refunds", "returns", "cancellation", "ticket"]
OrderStatus = Literal["pending", "processing", "shipped", "out_for_delivery", "delivered",
                      "cancelled", "returned", "exception"]


def customer_key(value: str) -> int:
    digits = value.removeprefix("CUST")
    if not digits.isascii() or not digits.isdigit() or len(digits) > 10:
        raise ValueError("Invalid customer identifier")
    key = int(digits)
    if not 0 < key <= 2147483647:
        raise ValueError("Invalid customer identifier")
    return key


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Customer(BaseModel):
    customer_id: int
    first_name: str
    last_name: str
    email: str
    loyalty_tier: str
    status: str


class Address(BaseModel):
    address_id: int
    label: str | None
    recipient_name: str
    line1: str
    line2: str | None
    city: str
    state: str
    postal_code: str
    country: str
    is_default_shipping: bool
    is_default_billing: bool


class OrderState(BaseModel):
    order_number: str
    status: OrderStatus


class Order(OrderState):
    order_id: int
    placed_at: str
    promised_delivery_date: str | None
    shipping_method: str
    currency: str
    subtotal_cents: int
    discount_cents: int
    shipping_cents: int
    tax_cents: int
    grand_total_cents: int


class Item(BaseModel):
    order_item_id: int
    product_id: int
    sku: str
    title: str
    quantity: int
    unit_price_cents: int
    line_total_cents: int


class Shipment(BaseModel):
    shipment_id: int
    carrier: str | None
    tracking_number: str | None
    tracking_url: str | None
    status: str
    shipped_at: str | None
    estimated_delivery_date: str | None
    delivered_at: str | None


class Payment(BaseModel):
    txn_type: str
    status: str
    amount_cents: int
    currency: str
    created_at: str


class History(BaseModel):
    status: str
    changed_at: str


class Refund(BaseModel):
    refund_id: int
    amount_cents: int
    method: str
    status: str
    issued_at: str | None
    policy_id: str | None


class Return(BaseModel):
    rma_number: str
    status: str
    reason: str
    requested_at: str


class Product(BaseModel):
    product_id: int
    sku: str
    title: str
    description: str | None
    currency: str
    price_cents: int
    is_returnable: bool


class Invoice(Order):
    items: list[Item]


class OrderDetails(Invoice):
    shipments: list[Shipment]
    payments: list[Payment]


class Delivery(BaseModel):
    promised_delivery_date: str | None
    shipments: list[Shipment]


class Eligibility(BaseModel):
    eligible: bool
    requires_review: bool = False
    reasons: list[str]
    policy_ids: list[str]
    deadline: str | None = None


class TicketInput(Input):
    subject: ShortText
    order_id: OrderId | None = None


class Ticket(BaseModel):
    ticket_id: str
    subject: str
    status: str
    order_number: str | None = None
    action: Action = "ticket"


class ChatInput(Input):
    customer_id: Identifier
    session_id: Identifier | None = None
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]

    @field_validator("customer_id")
    @classmethod
    def valid_customer(cls, value: str) -> str:
        customer_key(value)
        return value


class Citation(BaseModel):
    policy_id: str
    title: str
    path: str


class Confirmation(BaseModel):
    confirmation_id: str
    action: Action
    order_number: str | None
    expires_at: int


class ConfirmationInput(Input):
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_confirmation(cls, value):
        if value is not True:
            raise ValueError("Confirmation must be true")
        return value


class ChatOutput(BaseModel):
    session_id: str
    run_id: str
    answer: str
    citations: list[Citation]
    confirmation: Confirmation | None = None


class Session(BaseModel):
    session_id: str
    created_at: str


class Run(BaseModel):
    run_id: str
    session_id: str
    status: str
    intent: str | None
    duration_ms: int | None
    created_at: str
    request_id: str


class Message(BaseModel):
    run_id: str
    role: Literal["customer", "assistant"]
    body: str


class Step(BaseModel):
    step_id: int
    kind: str
    name: str
    status: str
    duration_ms: int | None
    policy_ids: list[str]


class Health(BaseModel):
    status: str
    dependencies: dict[str, bool]


class Error(BaseModel):
    code: str
    message: str
    request_id: str


class ErrorResponse(BaseModel):
    error: Error
