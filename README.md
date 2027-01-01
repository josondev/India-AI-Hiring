# Dellivery NDR Rescue

A multilingual, confirmation-first pilot for helping customers resolve failed
cash-on-delivery deliveries (non-delivery reports, or NDRs). It connects the
Dellivery TMS sandbox to a customer web chat, persists conversations and
shipment timelines, and gives operators a console for review and takeover.

> **Pilot, not production advice:** this repository targets a supplied mock TMS
> and a cost-constrained Azure proof of concept. It is not an official
> Dellivery product. Review the deployment, privacy, availability, and cost
> limitations before using real customer or shipment data.

## What it does

- Reads paginated NDR events from the TMS through a scheduled poller and
  deduplicates them before starting a conversation.
- Guides a customer in English, Hindi, Hinglish, or Tamil through a delivery
  reattempt, corrected address, prepaid switch, or return request.
- Validates delivery slots and pincode serviceability, then asks the customer
  to confirm before writing an outcome to the TMS.
- Retries TMS operations with bounded backoff and idempotency keys; records
  messages, outcomes, and operational events in a shipment timeline.
- Provides a signed-link customer chat and a separate authenticated Ops
  console with filters, conversation review, metrics, and human takeover.
- Honors `STOP`, handles abusive or ambiguous exchanges safely, and does not
  promise refunds, discounts, or guaranteed delivery.

Workflow decisions and allowed actions remain deterministic. The public demo
requires `GROQ_API_KEY` and uses Groq to generate live, contextual replies from
the recent conversation and the workflow's approved response; it does not
choose actions. It defaults to Groq's `openai/gpt-oss-120b` model and streams
reply tokens into the chat in order. Demo AI failures return an explicit
retryable error instead of a canned answer. Customer text and known PII are
masked before the prompt is sent to Groq. The customer chat is a web page, not
WhatsApp/SMS/Telegram. An operator must share its signed link through an
external channel. The scheduled reminder is recorded in the conversation
store; it is not sent to a customer. “Contacted” and “rescued” are not measured
unless an actual channel delivery and later delivery outcome are observed.

The public **Try the interactive demo** path requires no signup. It presents
synthetic conversations backed by a private temporary in-memory session and a
fake TMS writer. Each browser receives a separate session cookie, which expires
after 30 minutes. Customer replies are generated live; successful actions are
simulated, and no real shipment data, customer contact, or TMS write is
involved. Public account signup is intentionally not provided: the pilot has
no tenant-isolated operator identity, email verification, or account recovery
system.

## Architecture

```mermaid
flowchart LR
    TMS[Dellivery TMS sandbox] -->|Scheduled paginated polling| API[FastAPI API and workflow]
    Customer[Customer browser] <-->|Signed-link chat| API
    Ops[Reflex Ops console] <-->|Authenticated server-side API| API
    API --> DB[(Azure SQL or local SQLite)]
    API -->|Confirmed, idempotent writes| TMS
    Poller[Scheduled NDR poller] --> TMS
    Poller --> DB
    Reminders[Scheduled reminder worker] --> DB
```

Polling is the current NDR-ingestion path. The TMS client can register a
webhook, but a webhook receiver is not implemented. The durable database holds
conversation state, messages, timeline entries, opt-outs, and a transactional
TMS write outbox.

## Repository layout

| Path | Purpose |
| --- | --- |
| `api.py`, `workflow.py`, `demo.py` | FastAPI routes, confirmation-first workflow, and isolated synthetic demo runtime |
| `tms_client.py`, `integrations.py` | TMS HTTP client, retries, rate limiting, pagination, and NDR polling |
| `schema.py`, `address_parser.py`, `pii_guard.py` | Input models, address parsing, and PII safeguards |
| `outbox.py`, `credential_protection.py`, `chat_security.py` | Idempotent write processing, encrypted TMS credentials, and signed chat links |
| `web_pages.py` | Customer web chat and lightweight API-served Ops page |
| `ops_frontend/` | Reflex-based Ops console |
| `ndr_poller.py`, `reminder_worker.py` | Scheduled Container Apps job entry points |
| `eval_runner.py` | Offline replay of the labeled customer-conversation corpus |
| `tests/`, `e2e/` | Unit/API integration tests and Playwright browser journeys |
| `infra/`, `deploy.ps1` | Azure Bicep templates and deployment script |
| `docs/` | Discovery, API, TMS contract, safety, and deployment details |

## Run locally

Requirements: Python 3.13 and Node.js 22.22+ for the Reflex frontend.

Install dependencies from the repository root:

```powershell
python -m pip install -r requirements.txt -r ops_frontend/requirements.txt
```

In a PowerShell terminal, configure local-only credentials and start the API:

```powershell
$env:DATABASE_URL = "sqlite:///./dellivery_dev.sqlite3"
$env:ENABLE_EVAL_ENDPOINTS = "true"
$env:ENABLE_DEMO_MODE = "true"
$env:OPS_USERNAME = "pilot-ops"
$env:OPS_PASSWORD = [guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N")
"Local Ops password (copy it for the second terminal): $env:OPS_PASSWORD"
$env:TMS_KEY_ENCRYPTION_KEY = python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
$env:CHAT_LINK_SIGNING_KEY = python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:GROQ_API_KEY = "<your Groq API key for live demo replies>"
$env:PUBLIC_BASE_URL = "http://localhost:8000"
uvicorn api:app --host 127.0.0.1 --port 8000
```

Keep this terminal open. In a second PowerShell terminal, set the same Ops
credentials (use the same password value you generated above), configure the
API URL and Reflex secret, then run the console:

```powershell
$env:DELLIVERY_API_URL = "http://localhost:8000"
$env:OPS_USERNAME = "pilot-ops"
$env:OPS_PASSWORD = "<same-local-ops-password>"
$env:REFLEX_SECRET_KEY = python -c "import secrets; print(secrets.token_urlsafe(32))"
Set-Location ops_frontend
python -m reflex run --env dev --backend-host 127.0.0.1 --frontend-port 3000
```

Open `http://localhost:3000` and sign in with the local Ops username/password.
`/healthz` checks API process availability; it does not verify database
readiness or TMS connectivity.

With `ENABLE_DEMO_MODE=true`, open `http://localhost:8000/demo` to explore
synthetic customer journeys without signing in. Demo conversations are stored
only in an isolated in-memory database, replies require a working Groq key,
and all TMS writes are simulated. Do not put real customer or shipment
information in demo chats.

For the evaluation routes, create a sandbox tenant key and a test NDR using the
[TMS sandbox API](https://d2fx6o52qv8n2b.cloudfront.net/). Then call:

```powershell
$tms = "https://d2fx6o52qv8n2b.cloudfront.net"
$api = "http://127.0.0.1:8000"
$tenant = Invoke-RestMethod -Method Post -Uri "$tms/v1/sandbox/tenants" -ContentType "application/json" -Body (@{ name = "local-ndr-test" } | ConvertTo-Json)
$tmsKey = $tenant.api_key
$headers = @{ Authorization = "Bearer $tmsKey" }
$ndr = Invoke-RestMethod -Method Post -Uri "$tms/v1/sandbox/ndr" -Headers $headers -ContentType "application/json" -Body (@{ reason_code = "CUSTOMER_NOT_REACHABLE"; language = "en"; customer_name = "Pilot Test" } | ConvertTo-Json)
$awb = $ndr.awb

$started = Invoke-RestMethod -Method Post -Uri "$api/api/eval/conversations" -ContentType "application/json" -Body (@{ awb = $awb; tms_api_key = $tmsKey } | ConvertTo-Json)
$started | ConvertTo-Json -Depth 5

Invoke-RestMethod -Method Post -Uri "$api/api/eval/conversations/$($started.conversation_id)/messages" -ContentType "application/json" -Body (@{ text = "Tomorrow evening works for delivery." } | ConvertTo-Json)
```

Evaluation routes are opt-in and disabled unless `ENABLE_EVAL_ENDPOINTS=true`.
Use a sandbox key and test AWB; do not use customer data or production TMS
credentials in these examples. See [the evaluation API guide](docs/eval-api.md)
for response shapes and more details.

## Test and evaluate

Run the complete test suite:

```powershell
python -m unittest discover -s tests -v
```

The browser journeys use Playwright and a local in-memory demo server:

```powershell
npm ci
npx playwright install chromium
npm run test:e2e
```

The browser tests cover the public demo list and chat link, a confirmed
simulated outcome, and safe rendering of customer-entered text. CI installs
Chromium and runs these tests alongside the Python suite. This adds a small
Node test dependency and browser download, but no browser-testing service or
Docker dependency.

Replay the locally supplied 300-conversation corpus, when available:

```powershell
python eval_runner.py
```

The replay uses an in-memory TMS stub and makes no external TMS writes. The
corpus files are intentionally not committed. The runner reports outcome
accuracy by language and checks structured addresses and invalid-pincode
writes; it does not measure live channel delivery, serviceability, or reminder
timing.

## Deploy to Azure

The repository includes a manual GitHub Actions workflow at
`.github/workflows/deploy-azure.yml`. It deploys the API, Reflex console,
Azure SQL, Key Vault, Container Apps environment, and scheduled jobs. The
workflow uses GitHub OIDC, the protected `pilot-production` environment, and
repository variables `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, and
`AZURE_SUBSCRIPTION_ID`.

After verifying the target subscription, free-tier eligibility, regional
capacity, and expected charges, dispatch **Actions → Deploy pilot to Azure**
from `master` and explicitly confirm the SQL free-tier/cost review. The
deployment script can also be run from the repository root in PowerShell:

```powershell
.\deploy.ps1 -Apply -ConfirmAzureSqlFreeTier -MonthlyCostTargetUsd 10
```

The USD 10 value is a deployment review target, **not a hard spending cap**.
Azure budgets are alerts; they do not stop charges. The free SQL tier may pause
at its monthly compute limit and has no production SLA. Container Apps scale
to zero, so the first request after inactivity may experience cold-start delay.
The API health check and public demo do not wait for Azure SQL to resume; the
authenticated Ops dashboard still needs SQL and may take up to about two
minutes on its first request after a pause. A code-only deploy reuses a
successful base deployment. Use `-ReapplyBaseInfrastructure` only when
intentionally changing Azure infrastructure; it also regenerates several
application secrets. See [deployment and cost assumptions](docs/workflow-outbox.md)
before applying.

The deploy script stores generated application secrets in Key Vault. The Ops
username is `pilot-ops`; the generated password is not printed and must be
retrieved by an Azure identity authorized to read secrets from the vault. Never
put passwords, TMS keys, `.env` files, or pilot customer data in source control.

## Pilot data and verified references

The supplied pilot pack contains a client brief, kick-off transcript, 2,000
NDR events, and 300 sample conversations. These inputs are intentionally
excluded from Git; the public repository contains the implementation and
documentation, not the customer examples. Use the sandbox endpoint above to
create a tenant with its own NDRs and AWB identifiers.

- [Discovery, users, goals, scope, and risks](docs/discovery.md)
- [Evaluation routes and offline replay](docs/eval-api.md)
- [Verified TMS contract and remaining uncertainties](docs/tms-contract.md)
- [PII and address handling](docs/pii-address.md)
- [Persistence, outbox, deployment, and cost constraints](docs/workflow-outbox.md)

## Known pilot limitations

- No WhatsApp/SMS delivery provider or customer-contact proof is integrated.
- The reminder worker records a reminder; it does not deliver one externally.
- There is no webhook receiver; scheduled polling reconciles NDRs.
- Rescue and reattempt-success rates require observable downstream delivery
  outcomes; a successful TMS write alone is not a rescued shipment.
- Azure free-tier availability and costs depend on the subscription and shared
  quotas. This setup is for a constrained pilot, not production availability.
