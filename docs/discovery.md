# Dellivery NDR rescue pilot — discovery

## Users and current workflow

- **Customers** need a fast, understandable way to resolve a failed delivery in their preferred language: English, Hindi, Hinglish, or Tamil.
- **NDR desk operators** need to see the shipment context and conversation, take over safely, and handle cases automation cannot resolve.
- **Operations leadership and brands** need auditable outcomes and trustworthy measures of delivery recovery and cost.
- **TMS/courier teams** need one correct, confirmed outcome on the shipment so the next run follows the customer's instructions.

Today, Dellivery's 40-person NDR desk in Gurugram calls customers from a spreadsheet. The team reaches about 35% of customers, often after a shipment is already marked for return. First-attempt COD NDRs are reported at about 18%; the pilot-brand RTO baseline is separately reported as 31%. These figures describe different stages/populations and must not be conflated.

## Pilot objective and success measures

Contact each eligible NDR customer in chat within 30 minutes of the failed attempt, resolve eligible issues with the customer's consent, and record the confirmed outcome in the TMS. The contact SLA is **30 minutes of business-hours elapsed time**, measured in IST; its clock pauses outside 8:00 AM–9:00 PM IST.

The four-week goals in the client brief are:

- Reduce pilot-brand RTO rate from the stated 31% baseline to below 24%.
- Achieve reattempt success above 70%.
- Keep median time to resolve below two hours.

Report each metric with its cohort and denominator. RTO rate is RTO shipments divided by eligible pilot shipments in the agreed cohort. Reattempt success is delivered shipments divided by eligible reattempts whose delivery result is observable. Median time to resolve runs from NDR receipt to confirmed resolution; report unresolved cases separately. “Contacted” means the initial chat was successfully sent; “resolved” means the customer confirmed an allowed action and its required TMS write succeeded. A scheduled reattempt is not itself a rescue. “Rescued” requires a later TMS delivery result showing delivery rather than RTO. Track contact-within-SLA separately from contact rate.

Instrument actual model-token, infrastructure, and channel costs per conversation. Do not assume a rupee price or target before provider pricing and pilot usage are known. Once observed, cost per rescue can be reported as cost per contacted conversation divided by the rescue rate for that same contacted cohort.

## Scope and non-scope

**In scope:** ingest NDRs through webhook with polling reconciliation; initiate multilingual customer chat; collect and confirm a permitted resolution (valid reattempt slot, corrected serviceable address, prepaid switch, or confirmed RTO); enforce date, pincode, opt-out, and safety rules; write outcomes idempotently to the TMS; preserve a shipment timeline; offer one reminder then Ops handoff; provide a filtered Ops view, conversation review, human takeover, and pilot metrics.

**Out of scope for the first pilot:** replacing the TMS or courier application; autonomous refunds, discounts, or delivery guarantees; repeated reminders; automatic cancellation of an in-flight courier action after opt-out; broad CRM replacement; outbound voice; and a claim that a scheduled reattempt equals a rescued shipment. Ops must manually review/cancel when STOP arrives during an already in-flight write.

## Risks and controls

- **TMS flakiness, throttling, and ambiguous write results:** share a per-key rate limiter, bound waits/retries, honor `Retry-After`, persist idempotency keys, and reconcile uncertain writes before retrying.
- **Dropped webhooks or duplicate events:** poll as reconciliation and deduplicate durably by event/shipment identity.
- **Wrong address or delivery action:** extract structured fields from any turn, check pincode serviceability and date/slot rules, and require customer confirmation before writing.
- **Language, abuse, or misunderstood intent:** constrain automated actions, test all four languages against labeled conversations, close abusive exchanges politely, and route ambiguity to Ops.
- **PII exposure or unwanted contact:** mask names, phones, and pincodes before model prompts/logs; persist STOP before further messaging and escalate any write already in flight.
- **Misleading impact/cost claims:** keep the 18% first-attempt NDR and 31% pilot-brand RTO baselines distinct; publish cohort definitions, observed delivery outcomes, and actual cost inputs.

**Open measurement dependency:** confirm pilot eligibility, cohort windows, and how the TMS exposes final delivered/RTO status before publishing a rescue rate or comparing the four-week RTO target.
