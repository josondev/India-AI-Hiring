# Conversation workflow and transactional outbox

## Local development

Install dependencies with `python -m pip install -r requirements.txt`, then
run `python -m unittest discover -s tests -v`. The workflow defaults to a
local SQLite database (`dellivery_dev.sqlite3`), which is ignored by Git.

## Azure deployment target

Set `DATABASE_URL` to an Azure SQL Database URL using the SQLAlchemy
`mssql+mssqlpython://` driver. Azure SQL stores conversations, messages,
timeline events, opt-outs, and the TMS outbox in one transactional database.
The deployment uses a VNet service endpoint and a server-level VNet firewall
rule for the Container Apps subnet; it does not enable access from all Azure
services. The database is the source of truth; queue messages contain only an
outbox ID, never a customer message or address.

The database is configured for Azure SQL's lifetime free tier: 100,000
vCore-seconds, 32 GB of data, and 32 GB of locally redundant backup per month.
`AutoPause` at the free limit prevents paid database overages, but leaves the
database unavailable until the next calendar month and the free tier has no
SLA. This is a proof-of-concept tier, not a production availability promise.
The Azure for Students Starter offer is not eligible; verify the active
subscription's free-tier availability before deployment. The template uses
ACR Basic rather than Standard to reduce registry cost; verify the subscription's
ACR allowance and Container Apps free grants. Application hosting, Key Vault
operations, logs, and usage beyond other free grants can still incur charges.

SQL connections disable both the driver's pool and SQLAlchemy's `NullPool` so
closed requests do not leave pooled connections open. Azure's default idle
auto-pause delay for General Purpose serverless SQL is 60 minutes; the free
database offer rejects a custom idle-pause delay, so the template leaves it
unset. The poller and reminder jobs run every 30 minutes during 8 AM-9 PM IST
and skip database access outside that window. Their regular activity can keep
the database awake for much of the 13-hour window. At the minimum 0.5 vCore,
13 active hours/day is about 23,400 vCore-seconds/day, or 117,000 in five days,
which exceeds the 100,000 monthly free allowance. Actual use depends on job
activity, but a full five-day always-on pilot is not guaranteed on this tier.
Monitor Azure SQL's **Free amount remaining** metric closely; on exhaustion,
AutoPause makes the database and app unavailable until the monthly reset.
Container Apps should use consumption-only scaling with zero minimum replicas.
The Container Apps environment sends platform logs to Log Analytics. The
workspace daily cap is set to Azure's documented 0.023-GB minimum (about
0.69 GB/month if reached every day). Microsoft's Azure Monitor pricing page
lists the first 5 GB/month per billing account as free; this depends on other
services sharing that account allowance. Above the shared grant, 0.69 GB at
the current Central India retail ingestion rate of $3.22/GB is about $2.22 per
month, before any cap overshoot. The daily cap is a safeguard, not a hard
spend limit, and hitting it pauses log collection. Operational conversation
history remains in the database timeline. Key Vault, private DNS queries, ACR
build tasks, and usage above free quotas can still incur charges. Free amounts
expire, and Azure budgets notify but do not hard-stop spending, so re-check
costs before deployment and before the free period ends.

After confirming the SQL free-tier option, regional capacity, ACR allowance,
and expected costs in the subscription, deploy from the repository root with
`.\deploy.ps1 -Apply -ConfirmAzureSqlFreeTier`. The script uses the dedicated
`India-AI-Hiring` resource group, generates application secrets into temporary
files that it removes, builds the API and Reflex Ops containers separately in
ACR, and stores secrets in Key Vault. The API/customer chat and Reflex console
run as separate scale-to-zero Container Apps. The Reflex server calls the
authenticated Ops API server-to-server; the browser never receives the API
Basic-auth credentials. The script checks the API health endpoint, the Ops API
authentication, and the Reflex page. The ACR cloud builds may have one-time
task charges; no local Docker installation is needed. The script does not
create Service Bus resources.

On subsequent code releases, the deployment reuses a successful
`dellivery-base` deployment and skips the SQL/networking template, the 45-second
database wait, and application-secret rotation. This keeps releases focused on
the image build and Container Apps deployment. Pass
`-ReapplyBaseInfrastructure` only for intentional infrastructure changes; that
path reruns the infrastructure what-if and redeploys the base template.

The API creates its SQL-backed workflow store only when a database-backed
endpoint is first used, so `/healthz` and the isolated public demo can start
without waiting for a paused SQL database. The authenticated Ops console does
use SQL; its API request timeout allows up to 120 seconds for SQL to resume.
Scale-to-zero app cold starts and SQL auto-pause are still cost-saving tradeoffs,
not removed by this change.

## GitHub Actions and cost bounds

`.github/workflows/ci.yml` runs unit tests and the offline replay, compiles both
Bicep templates, validates the PowerShell deployment script, and builds both
container images on pull requests and pushes to `master`. The template uses ACR
Basic, currently about $0.1666/day (approximately $5/month) in Central India.
Container Apps consumption includes 180,000 vCPU-seconds, 360,000 GiB-seconds,
and two million requests monthly per subscription; usage above shared grants
can be billed. The manual
`.github/workflows/deploy-azure.yml` job uses OIDC and is protected by the
GitHub `pilot-production` environment. Configure the environment reviewers
and repository variables `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, and
`AZURE_SUBSCRIPTION_ID`; create an Azure federated credential matching the
exact subject GitHub presents for this repository and environment. GitHub may
use immutable owner/repository IDs in that subject. A human must explicitly
confirm SQL free-tier eligibility/capacity and the USD 10/month cost review to
dispatch the deployment. CI does not deploy on every push.

The Azure templates set both Container Apps to zero minimum and one maximum
replica, allocate each container 0.25 vCPU/0.5 GiB, and serialize scheduled
jobs to one replica with a five-minute timeout. Azure SQL is capped at 32 GB
and pauses at its monthly free compute limit; Log Analytics ingestion is capped
at 0.023 GB/day. These limit application scale and specific service consumption,
not the total invoice. Azure Cost Management budgets only send delayed alerts;
they do not stop usage. Student credit spending limits, when enabled, cap
eligible credit exhaustion at the remaining credit balance, not at USD 10, and
can suspend the subscription. Confirm the subscription's spending-limit state
and use budget alerts before any deployment; do not treat them as a hard
monthly dollar ceiling.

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
lock duration to at least two minutes and SQL connection/command
timeouts to remain within the application's bounded request policy. The
Service Bus consumer defaults to one message at a time so an unrenewed lock is
not held while processing a batch.

Every API and polling-worker TMS client uses a database-backed sliding-window
limiter, keyed by a one-way hash of the tenant API key. It allows 28 calls per
60 seconds, leaving headroom below the sandbox's 30-call ceiling. The limiter
serializes budget checks with transaction-scoped SQL Server application locks
(or SQLite's immediate transaction locally), and a caller that cannot acquire
a slot within the bounded wait receives a retryable error.

## NDR polling and customer chat

Run `python ndr_poller.py` on a schedule with `DATABASE_URL`, `TMS_API_KEY`,
and `TMS_KEY_ENCRYPTION_KEY` configured. Each run reads the newest open-NDR
page and one rotating historical page, then deduplicates by NDR ID in the
workflow store before starting a conversation. This is bounded polling, not a
full history scan. TMS webhook registration is supported by the client, but a
webhook receiver is not yet implemented; polling is the current ingestion path.

The customer chat is a signed-link web page served by the API container. The
separate Reflex Ops console can create a
seven-day link, but an operator must currently send it to the customer through
an external channel. The scheduled reminder worker adds one reminder to the
conversation timeline/store; it does not send a WhatsApp, SMS, or push message.
Do not count link creation or a stored reminder as customer contact.

`/ops/*` uses separately configured HTTP Basic credentials and fails closed if
they are missing. The Reflex container authenticates operators before making
server-side requests to these routes. Use HTTPS at the ingress and keep
credentials in Key Vault. The public `/chat` page only exposes a conversation
after validating its signed bearer token.

## Safety and scope

The conversation policy is deterministic in this chunk; no LLM is called.
Customer text is stored for the Ops conversation view, and structured address
values are stored in the database/outbox. Restrict database access, retain
Azure SQL encryption at rest, and never log raw message text or outbox
payloads.

`STOP` is committed before an opt-out write is queued. Pending delivery actions
are canceled. If an action is already in flight, the timeline records the race
and requires Ops to cancel manually; the system does not claim it can retract a
request already sent to the TMS.

Service Bus infrastructure is an adapter target only; provision it after local
workflow tests pass and region/SKU availability and student credit are checked.
