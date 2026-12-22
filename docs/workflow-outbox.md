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

The in-process TMS limiter is not sufficient with multiple replicas. Replace it
with the database-backed shared limiter before scaling API/worker replicas;
until then run a single TMS-calling worker replica.

## Safety and scope

The conversation policy is deterministic in this chunk; no LLM is called.
Customer text is stored for the future Ops conversation view, and structured
address values are stored in the database/outbox. Restrict database access,
use Azure PostgreSQL encryption at rest, keep diagnostic query logging from
capturing bind values, and never log raw message text or outbox payloads.

`STOP` is committed before an opt-out write is queued. Pending delivery actions
are canceled. If an action is already in flight, the timeline records the race
and requires Ops to cancel manually; the system does not claim it can retract a
request already sent to the TMS.

Service Bus infrastructure is an adapter target only; provision it after local
workflow tests pass and region/SKU availability and student credit are checked.
