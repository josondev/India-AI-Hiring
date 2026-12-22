# Conversation workflow and transactional outbox

## Local development

Install dependencies with `python -m pip install -r requirements.txt`, then
run `python -m unittest discover -s tests -v`. The workflow defaults to a
local SQLite database (`dellivery_dev.sqlite3`), which is ignored by Git.

## Azure deployment target

Set `DATABASE_URL` to an Azure Database for PostgreSQL URL using the
`postgresql+psycopg2://` SQLAlchemy driver. PostgreSQL stores conversations,
messages, timeline events, opt-outs, and the TMS outbox in one transactional
database. Enable the service's encryption at rest and configure network access
for the Container Apps environment. The database is the source of truth; queue
messages contain only an outbox ID, never a customer message or address.

The cost-optimized Bicep template matches the
[Azure for Students](https://azure.microsoft.com/en-us/free/students/) free
amounts: PostgreSQL Flexible Server B1ms with 32 GB storage, and ACR Standard.
Microsoft's offer page lists these as 12-month amounts for eligible new Azure
customers; the account's eligibility and remaining free period have not been
verified.
Container Apps should use consumption-only scaling with zero minimum replicas.
The Container Apps environment sends platform logs to Log Analytics with a
0.1-GB/day ingestion cap (at most about 3 GB/month). Microsoft's Azure Monitor
pricing page lists the first 5 GB/month per billing account as free; this
depends on other services sharing that account allowance. If the daily cap is
hit, further ingestion pauses for the day. Operational conversation history
remains in the database timeline. Key Vault, private DNS queries, ACR build
tasks, and usage above free quotas can still incur charges. Free amounts
expire, and Azure budgets notify but do not hard-stop spending, so re-check
costs before deployment and before the free period ends.

After confirming the free allowances in the subscription, deploy from the
repository root with `.\deploy.ps1 -Apply -ConfirmStudentFreeTiers`. The script
uses the dedicated `India-AI-Hiring` resource group, generates
application secrets into temporary files that it removes, and stores them in
Key Vault. It enables the required evaluation hooks and verifies the API health
endpoint and unauthenticated Ops rejection. The single ACR cloud build may have
a small one-time task charge; no local Docker installation is needed. The
script does not create Service Bus resources.

Create a Service Bus queue with duplicate detection enabled and grant the API
identity **Azure Service Bus Data Sender** and the worker identity **Azure
Service Bus Data Receiver**. `AzureServiceBusQueue` and
`AzureServiceBusConsumer` use `DefaultAzureCredential`, which resolves to the
Container Apps managed identity when deployed. Set `SERVICE_BUS_NAMESPACE` to
the fully qualified namespace and `SERVICE_BUS_QUEUE` to the queue name.

The outbox row commits before any queue publication. A relay may publish an ID
more than once; the worker claims it transactionally, and only one consumer can
move a pending action to in-flight. A duplicate/late message is an idempotent
no-op. If a worker crashes while writing, the lease expires and the same
persisted TMS idempotency key is reused. Configure Azure Service Bus message
lock duration to at least two minutes and PostgreSQL connection/command
timeouts to remain within the application's bounded request policy. The
Service Bus consumer defaults to one message at a time so an unrenewed lock is
not held while processing a batch.

Every API and polling-worker TMS client uses a database-backed sliding-window
limiter, keyed by a one-way hash of the tenant API key. It allows 28 calls per
60 seconds, leaving headroom below the sandbox's 30-call ceiling. The limiter
serializes budget checks in PostgreSQL (or SQLite locally), and a caller that
cannot acquire a slot within the bounded wait receives a retryable error.

## NDR polling and customer chat

Run `python ndr_poller.py` on a schedule with `DATABASE_URL`, `TMS_API_KEY`,
and `TMS_KEY_ENCRYPTION_KEY` configured. Each run reads the newest open-NDR
page and one rotating historical page, then deduplicates by NDR ID in the
workflow store before starting a conversation. This is bounded polling, not a
full history scan. TMS webhook registration is supported by the client, but a
webhook receiver is not yet implemented; polling is the current ingestion path.

The customer chat is a signed-link web page. The Ops console can create a
seven-day link, but an operator must currently send it to the customer through
an external channel. The scheduled reminder worker adds one reminder to the
conversation timeline/store; it does not send a WhatsApp, SMS, or push message.
Do not count link creation or a stored reminder as customer contact.

`/ops/*` uses separately configured HTTP Basic credentials and fails closed if
they are missing. Use HTTPS at the ingress and keep those credentials in Key
Vault. The public `/chat` page only exposes a conversation after validating its
signed bearer token.

## Safety and scope

The conversation policy is deterministic in this chunk; no LLM is called.
Customer text is stored for the Ops conversation view, and structured address
values are stored in the database/outbox. Restrict database access, use Azure
PostgreSQL encryption at rest, and never log raw message text or outbox
payloads.

`STOP` is committed before an opt-out write is queued. Pending delivery actions
are canceled. If an action is already in flight, the timeline records the race
and requires Ops to cancel manually; the system does not claim it can retract a
request already sent to the TMS.

Service Bus infrastructure is an adapter target only; provision it after local
workflow tests pass and region/SKU availability and student credit are checked.
