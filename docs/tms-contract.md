# Verified Dellivery TMS sandbox contract

Verified against a newly created sandbox tenant on 2026-12-22. All identifiers,
credentials, and customer values were excluded from the recorded results.

## Observed responses

- `POST /v1/sandbox/tenants` returns HTTP 201 and fields `tenant_id`,
  `api_key`, and `ndr_events`. The probe tenant contained 2,000 seeded NDRs.
- `POST /v1/sandbox/ndr` returns HTTP 201 with an NDR event containing
  `ndr_id`, `awb`, `brand`, `reason_code`, `courier_remark`, `attempt_no`,
  `attempted_at`, `payment_mode`, `cod_amount`, `customer`, `address`, and
  `items`.
- `GET /v1/ndr?status=open&page=1&per_page=3` returns HTTP 200 with
  `{data, page, per_page, total, next_page}`. The requested page size of 3
  was honored; page 1 returned `next_page: 2`, page 2 returned
  `next_page: 3`. The list data contains the same NDR event fields; the
  AWB-filtered response used the same envelope and included an NDR `status`.
- `GET /v1/shipments/{awb}` returns HTTP 200 with
  `{awb, brand, status, payment_mode, cod_amount, address, next_attempt,
  opted_out, timeline}`. Timeline entries contain `{at, event, detail}`.
- `GET /v1/pincodes/{pincode}` returns HTTP 200 with
  `{pincode, valid, serviceable}`.
- `POST /v1/shipments/{awb}/reattempt` returned HTTP 200. Replaying the same
  request with the same `Idempotency-Key` left the shipment timeline at one
  new event, rather than adding a duplicate.
- `POST /v1/webhooks` returned HTTP 200 with `{url}`.

## Still unverified

- A registered webhook was not delivered to a controlled receiver, so request
  signature headers (including whether `X-Signature` exists and how to verify
  it) remain unknown. Do not treat webhook authenticity as verified; polling
  remains the reconciliation path until a receiver test confirms the contract.
- Exact response payloads for address, prepaid, RTO, and opt-out writes were not
  individually probed. The client preserves their common response fields
  without assuming action-specific fields.
- Pagination was verified for an explicitly requested page size of 3. The
  documented default of 50 is supported by the client but has not been
  independently verified as the server default or maximum.

## Client behavior and deployment boundary

The client retries transient server and transport failures within a bounded
budget, honors `Retry-After`, and requires an idempotency key for every write.
It follows the server's `next_page` cursor and rejects non-advancing cursors.
Its default limiter is shared across client instances in one Python process.
Before running multiple API/worker replicas, replace or wrap it with a
cross-process limiter backed by the durable database so all replicas share the
per-key 30-requests-per-minute budget.
