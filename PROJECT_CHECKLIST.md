# Dellivery NDR Rescue — Project Checklist

The order prioritizes the mandatory pilot requirements. The seven locked limits are implementation constraints within those chunks, not a replacement for core scope. Mark a chunk complete only after its acceptance checks pass; add a short result below each completed chunk and commit each coherent milestone.

## 0. Project setup

- [x] Create this prioritized checklist to track scope, acceptance, and completed work.
- [x] Initialize Git locally; verify all supplied pilot-pack files are ignored and untracked.
- [x] Create and connect `josondev/India-AI-Hiring` as a private GitHub repository during development.
- [ ] At final release, verify no pilot-pack files or secrets are tracked, then make the GitHub repository public as required by the brief.

## 1. Discovery and acceptance criteria — M1

- [ ] Add `docs/discovery.md` (maximum two pages): users, current workflow, scope/non-scope, risks, and measurable success metrics.
- [ ] Separate the 18% first-attempt failure figure from the 31% pilot-brand RTO baseline; define each metric's denominator.
- [ ] Define contacted, resolved, rescued, reattempt success, and time-to-resolve precisely; a scheduled reattempt is not itself a rescue.
- [ ] Define the 30-minute contact SLA as business-hours elapsed, pausing outside 8 AM–9 PM IST.

## 2. Verify TMS contract, then build reliable integration — M2

- [ ] Create a dedicated sandbox tenant and capture representative, redacted responses for NDR list/detail, shipment timeline, pincode, and each write.
- [ ] Verify actual pagination/page-size behavior, list payload completeness, webhook headers/signature behavior, rate-limit responses, and write idempotency; treat undocumented details as unverified until tested.
- [ ] Implement typed schemas and a TMS client with pagination, bounded timeouts, retries/backoff for transient failures, and a shared per-key limiter below 30 requests/minute that honors `Retry-After`.
- [ ] Persist and reuse each write's idempotency key across retries; handle a successful write with a lost response without creating a duplicate action.
- [ ] For eval requests delayed by the shared limiter, enforce bounded client/server waits and return a structured retryable response when the budget is exhausted.

## 3. Safe multilingual conversation and structured extraction — M3, M6

- [ ] Add PII masking for names, phone numbers, and pincodes before model prompts and logs; keep raw customer data out of third-party AI telemetry.
- [ ] Build structured address extraction (`line_1`, `landmark`, `city`, `pincode`) that can use details supplied in any customer turn.
- [ ] Write and run messy Hinglish and Tamil address-parser tests before relying on extraction in the conversation flow.
- [ ] Implement reason-specific flows for reattempt, address correction, prepaid switch, refusal/RTO, off-topic messages, abuse, and discount requests.
- [ ] Validate pincode serviceability and reattempt dates (today through three days ahead in IST, excluding Sundays) before write-back.
- [ ] Confirm proposed actions with the customer; never promise refunds, discounts, or unsupported delivery outcomes.
- [ ] Send at most one reminder after no reply; hand off to Ops afterward.
- [ ] Handle `STOP` before other intent processing and prevent all future outbound messages for the opted-out customer.

## 4. Durable workflow, idempotent write-back, and shipment timeline — M2, M4, M6

- [ ] Implement durable event inbox and write outbox so duplicate NDR/webhook deliveries and worker restarts do not lose or duplicate work.
- [ ] Persist state transitions and an append-only per-shipment timeline for intake, messages, validation, confirmations, write attempts/results, opt-out, and handoff.
- [ ] Make the `STOP`/in-flight write race explicit: record opt-out, log the in-flight race, and escalate the shipment to Ops for manual cancellation.
- [ ] Reconcile ambiguous writes against the TMS using the persisted idempotency key and shipment timeline; surface unresolved write failures explicitly.

## 5. Evaluation routes and labeled replay — M3, M4, M6, Engineering

- [ ] Implement the exact evaluation start and message endpoints and response shapes from the brief; keep them separate from customer-chat and Ops authentication.
- [ ] Ensure evaluation message responses wait for agent actions and required TMS write-back, subject to the bounded timeout/retryable behavior in chunk 2.
- [ ] Replay all 300 labeled conversations and report outcome accuracy by language and action, including Hinglish/Tamil address extraction.
- [ ] Test opt-out, abuse, no-reply reminder limits, serviceability failures, invalid dates, duplicate events, rate-limit exhaustion, and lost successful write responses.

## 6. Operations console and scoped access — M5

- [ ] Add a live shipment list with useful status/reason filters, conversation and timeline view, and human takeover.
- [ ] Add contacted, resolved, rescued, rescue-rate, and time-to-resolve metrics using the definitions from chunk 1.
- [ ] Enforce Ops authentication on `/ops/*`; do not blanket-protect evaluation routes or signed customer-chat routes with Easy Auth.
- [ ] Ensure takeover pauses automation and records the operator action in the timeline.

## 7. Cost instrumentation, documentation, and Azure deployment — Engineering, G1

- [ ] Record real token, infrastructure, and channel costs per conversation without logging PII.
- [ ] Calculate cost per rescue only when actual pricing tiers and observed rescue rate are available: cost per contacted divided by rescue rate.
- [ ] Document local setup, environment variables, tests, operational limits, and deployment.
- [ ] Deploy to Azure only after the local core path and evaluation gates pass; use managed identity/secret storage and verify deployed health and evaluation flows.

## Completed chunks

### Project checklist created

Prioritized the mandatory pilot requirements, embedded the seven locked constraints into their dependent chunks, and added acceptance checks so completion is evidence-based.

### Local repository hygiene established

Initialized Git and verified with `git check-ignore -v` that `README.md`, `client_brief.md`, `kickoff_transcript.md`, `ndr_events.jsonl`, `sample_conversations.jsonl`, and `diagram.txt` are ignored. Git status shows only `.gitignore` and this checklist as untracked; none of the supplied pack files are staged or tracked.

### GitHub publication plan agreed

Use a private repository during development and publish it only at final release, after checking tracked files and secrets.

### Private GitHub repository connected

Created `https://github.com/josondev/India-AI-Hiring` as private, configured it as `origin`, and pushed the initial setup commit. The repository is clean and tracks `master`; the supplied pilot-pack files remain ignored locally.
