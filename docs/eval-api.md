# Evaluation API

The evaluator endpoints are opt-in. Run the API locally with:

```powershell
$env:ENABLE_EVAL_ENDPOINTS = "true"
$env:TMS_KEY_ENCRYPTION_KEY = (python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
$env:DATABASE_URL = "sqlite:///./dellivery_dev.sqlite3"
uvicorn api:app --host 127.0.0.1 --port 8000
```

In Azure, configure `TMS_KEY_ENCRYPTION_KEY` from Key Vault and use a managed
PostgreSQL connection for `DATABASE_URL`. Keep evaluation routes disabled in
deployments that do not need them. `/healthz` is available regardless of the
evaluation flag.

## Routes

- `POST /api/eval/conversations` accepts `{"awb": "...", "tms_api_key": "..."}`.
  It reads the NDR using that key and returns a conversation ID plus initial
  `{ "text": "..." }` messages.
- `POST /api/eval/conversations/{id}/messages` accepts `{"text": "..."}` and
  returns the agent's `{ "text": "..." }` replies after processing any
  confirmation-gated TMS write.

TMS keys are encrypted before persistence and are not included in API response
models. A TMS credential must be available to decrypt existing conversations;
back up the Key Vault key accordingly. Requests that exhaust the bounded TMS
retry or rate-limit wait return a retryable `503` with `Retry-After`, rather
than reporting a successful update. A retried message can resume a persisted
pending action using its original idempotency key.

These are evaluation routes, not customer-facing signed chat routes. Do not
expose them as a public customer channel. Operations authentication and the
customer channel are separate remaining delivery work.

## Offline corpus replay

Run `python eval_runner.py` with the locally supplied `sample_conversations.jsonl`
to replay the 300 labeled examples against an in-memory TMS stub. The runner
prints outcome accuracy overall and by language, exact structured address
matches, invalid-pincode write checks, and confirms that it made zero external
TMS writes. It does not measure live pincode serviceability, channel delivery,
or reminder timing.
