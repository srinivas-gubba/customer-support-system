# Customer support API

Two FastAPI services use the existing `_DB/ecommerce.db` dataset and `_KB` policy articles. The public agent service runs a LangGraph workflow and calls internal commerce tools over HTTP. The workflow uses intent rules and lexical policy retrieval and runs locally without a model key. See [the endpoint contract](docs/api.md) for the routes and field-level OpenAPI locations below.

## Run locally

Use Python 3.11 or newer from the repository root. The commands below are for PowerShell.

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

Set two distinct random JWT_SECRET and TOOL_SECRET values of at least 32 characters in .env. Run the one-time state initialization and start the tool API in one terminal.

```powershell
.venv/Scripts/python.exe -m support.bootstrap
.venv/Scripts/python.exe -m uvicorn support.tool_api:application --port 8001 --no-access-log
```

In a second terminal start the public API.

```powershell
.venv/Scripts/python.exe -m uvicorn support.agent_api:application --port 8000 --no-access-log
```

The agent OpenAPI UI is at `http://127.0.0.1:8000/docs` and the local tool UI is at `http://127.0.0.1:8001/docs`. Tool calls require the service key and a customer token. The frontend uses only the agent port.

## Try the API

```powershell
$token = .venv/Scripts/python.exe -m support.dev_token 1
$headers = @{ Authorization = "Bearer $token" }
$chat = 'http://127.0.0.1:8000/api/v1/agent/chat'
$response = Invoke-RestMethod -Method Post -Uri $chat -Headers $headers -ContentType 'application/json' -Body '{"customer_id":"1","message":"Where is my latest order?"}'
$response | ConvertTo-Json -Depth 8
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/agent/runs/$($response.run_id)/tools" -Headers $headers
```

The response shape is shown below. Identifiers and shipment details depend on the dataset.

```json
{
  "session_id": "1e60643045134a328d300d9ab560b201",
  "run_id": "6cd4146199ed4d49bdecc003d24a391f",
  "answer": "ORD-100007: USPS: delivered, tracking 9400000000000000000000.",
  "citations": [],
  "confirmation": null
}
```

For the confirmation workflow, issue a token for customer 5 and send `I want to cancel order ORD-100005`. After displaying the proposal and receiving an explicit confirmation from the customer, POST `{"confirmed":true}` to `/api/v1/agent/sessions/{session_id}/confirmations/{confirmation_id}`. A successful request returns a ticket with `status: requested`. Retrying with the same confirmation returns the same ticket.

## PostgreSQL with Docker Compose

Set URL-safe random values for POSTGRES_PASSWORD and SUPPORT_STATE_PASSWORD in .env, in addition to the two API secrets. Initialize a fresh database and import the existing commerce rows once.

```powershell
docker compose up -d postgres
docker compose run --rm tools python -m support.bootstrap --import-commerce
docker compose up -d tools agent
```

The importer preserves the existing business keys, relational links and integer-cent values. It reads source SQLite data without modifying it, copies tables and indexes, and adapts SQLite-specific column syntax. The API implements the policy logic used by these endpoints in Python, so the import omits the SQLite views and triggers. The agent runtime uses a separate PostgreSQL database and role. Only port 8000 is published.

| Setting | Purpose |
| --- | --- |
| JWT_SECRET, JWT_ISSUER, JWT_AUDIENCE | Validate short-lived HS256 bearer tokens with a numeric customer subject |
| TOOL_SECRET, TOOL_URL | Authenticate internal tool calls and locate the tool service |
| COMMERCE_URL | Commerce DB for the tool service, defaulting to the read-only SQLite snapshot |
| STATE_URL | Shared service state, defaulting to a local SQLite file |
| KNOWLEDGE_PATH, SHOP_NAME | Policy directory and store name used in summaries |
| REQUESTS_PER_MINUTE | Fixed-window budget per authenticated customer and service |

The token script is a local development utility. A deployment must issue JWTs through a verified customer identity flow and map the subject to the commerce customer ID. Commerce eligibility is a preliminary policy decision. Confirmed writes queue support requests, and the provided dataset has no payment, fulfillment, carrier or staff-workflow integration. Connect those systems to complete and reconcile transactions. This sample uses HS256 and an internal service key. Deploy behind TLS, keep the tool service private, and configure retention and access controls for the state store, which contains transcripts and ticket records.

## Tests

```powershell
.venv/Scripts/python.exe -m pytest -q
```

The suite exercises both ASGI applications in-process with the existing SQLite dataset. It covers customer ownership, payment field filtering, policy retrieval, order tracking, traces, explicit confirmation, replay safety and the holiday return window.
