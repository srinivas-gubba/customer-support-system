# Customer support API

The public FastAPI app serves chat, confirmation and customer-owned history. A separate internal FastAPI app serves commerce tools. LangGraph receives a typed HTTP client and a knowledge index. The internal app validates the same customer JWT plus an internal service key. Commerce queries are scoped by the authenticated customer. The existing SQLite snapshot is the development dataset and the source for a one-time PostgreSQL import. API-owned state lives in separate tables.

All routes below use the prefix `/api/v1`. Money is in integer cents. Order identifiers accept the existing integer ID or an order number such as ORD-100001. Customer identifiers are numeric, with CUST1001 accepted as an alias for 1001. Dates supplied by the commerce snapshot are UTC. Lists accept offset and limit, with a maximum limit of 100. Customer orders support status and newest/oldest sorting. Error responses contain code, message and request_id under error.

## Internal tool contract

| Method and route | Input | Success response |
| --- | --- | --- |
| GET /customers/{customer_id} | Customer ID | Customer profile |
| GET /customers/{customer_id}/orders | Customer ID, pagination, optional status and sort | Order summaries |
| GET /customers/{customer_id}/addresses | Customer ID, pagination | Saved addresses |
| GET /orders/{order_id} | Order ID | Order with items, shipments and payment events |
| GET /orders/{order_id}/status | Order ID | Order status |
| GET /orders/{order_id}/tracking | Order ID, pagination | Shipment tracking and estimates |
| GET /orders/{order_id}/items | Order ID, pagination | Order lines |
| GET /orders/{order_id}/payment | Order ID, pagination | Payment events |
| GET /orders/{order_id}/history | Order ID, pagination | Order status changes |
| GET /orders/{order_id}/refund-eligibility | Order ID | Policy decision with reasons |
| GET /orders/{order_id}/return-eligibility | Order ID | Policy decision with reasons |
| GET /orders/{order_id}/cancellation-eligibility | Order ID | Policy decision with reasons |
| GET /orders/{order_id}/refunds | Order ID, pagination | Refund records |
| GET /orders/{order_id}/returns | Order ID, pagination | Return records |
| GET /orders/{order_id}/invoice | Order ID | Invoice summary with totals and lines |
| GET /orders/{order_id}/delivery-estimate | Order ID, pagination | Checkout and shipment estimates |
| GET /products/{product_id} | Product ID | Public catalog fields |
| GET /products | Pagination and optional title/SKU search | Active catalog products |
| GET /tickets/{ticket_id} | Ticket ID | Customer-owned support ticket |
| POST /orders/{order_id}/refunds, /returns, /cancellation | Confirmed action ID in Idempotency-Key | Durable support request, 202 |
| POST /tickets | Subject, optional order ID and Idempotency-Key | Support ticket, 201 |

Refund, return and cancellation requests enter the support queue. An accepted request does not represent a processor settlement, carrier label or fulfillment cancellation. The provided assets do not include those integrations or an approval processor. The API rechecks eligibility before queueing and deduplicates retries. The confirmation route is the only public path to these writes.

## Public agent contract

| Method and route | Input | Success response |
| --- | --- | --- |
| POST /agent/chat | customer_id, optional session_id, message | Answer, citations, session/run IDs and optional confirmation |
| POST /agent/sessions/{session_id}/confirmations/{confirmation_id} | confirmed=true and owning JWT | Accepted support request |
| GET /agent/sessions/{session_id} | Session ID | Session metadata |
| GET /agent/sessions/{session_id}/messages | Session ID and pagination | Customer transcript |
| GET /agent/sessions/{session_id}/traces | Session ID and pagination | Run summaries |
| GET /agent/runs/{run_id} | Run ID | Run status and timing |
| GET /agent/runs/{run_id}/steps | Run ID and pagination | Structured execution events |
| GET /agent/runs/{run_id}/tools | Run ID and pagination | Tool execution metadata |
| GET /agent/health | None | Dependency status, 503 when unavailable |

Structured events carry tool names, status, timing and policy IDs. The owner-only messages route holds the question and answer. Run metadata holds the intent and transcript references. The tool events omit request and response bodies. OpenAPI includes concrete field-level contracts.
