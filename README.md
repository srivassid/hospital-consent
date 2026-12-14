# Hospital consent ledger

First slice of the "Hospital DPDP Platform Build Plan" (Tab 1.pdf): one thread end to end.

**notice → consent (or other lawful basis) → withdrawal reaching every system → evidence an auditor can read**

## What is built

| Plan stage | Here |
|---|---|
| 1. Assessment kit | `/assessment`: 23-question gap questionnaire, weighted score, gaps ranked with a fix for each (website check for cookies/trackers is **not** built) |
| 2. Register | `/register`: purposes with lawful basis, data categories and retention; systems; vendors with agreement expiry; CSV export as a record of processing |
| 3. Consent and notice | Versioned, hashed, immutable notices per language; consent events record the exact notice version shown; channels `web`, `front_desk`, `otp_link`, `api`, `paper_scan`; guardian flow for under-18s with proof recorded; marketing blocked for children; re-consent list at 18 |
| 4. Withdrawal propagation | `GET /api/v1/check`; outbox row per linked system in the same transaction as the event; signed webhooks with retry/backoff; pull endpoint for systems without webhooks; per-system acknowledgement; overdue and failed shown on the dashboard |
| Evidence | Append-only consent table and audit log (database triggers), SHA-256 hash chain with `/api/v1/ledger/verify`, status always derived from the latest event |

**Not built:** OTP sending and the patient-facing widget (the `otp_link` channel is only a label), rights requests and deadlines, breach incident clocks, discovery scanner, HL7/FHIR adapters, Postgres + row-level security, React front end, Docker. Stages 5 and 6 of the plan.

## Run it

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m hospitalconsent.seed          # synthetic demo data only
.venv/bin/uvicorn hospitalconsent.app:app --port 8000
```

Console: http://localhost:8000 (HTTP Basic, any username). The API key and console password are generated into `data/keys.json` (gitignored) on first run, or set `HDP_API_KEY` and `HDP_ADMIN_PASSWORD`. `HDP_DB` points at another SQLite file.

Demo of "withdraw marketing consent and watch the CRM stop":

```bash
.venv/bin/python -m hospitalconsent.seed --show-secret     # prints the CRM secret on first seed
CRM_SECRET=<secret> HDP_URL=http://127.0.0.1:8000 .venv/bin/python -m hospitalconsent.mock_crm   # :9001
# then record and withdraw consent for DEMO-0001 / marketing_sms in the console and watch the CRM log
```

## API (Bearer `HDP_API_KEY`)

```
GET  /api/v1/check?principal=UHID&purpose=code[&emergency=true]   -> {allowed, basis, reason, ...}
POST /api/v1/consents   {principal, purpose, action: granted|withdrawn, channel, actor, representative_id?}
GET  /api/v1/consents/{principal}
GET  /api/v1/ledger/verify
POST /api/v1/principals {ref, name, phone?, dob?, language?}
```

Systems use their own secret (shown on the register page): `GET /api/v1/outbox`, `POST /api/v1/propagation/{id}/ack`. Webhooks carry `X-HDP-Signature`, an HMAC-SHA256 of the body with that secret. `check` fails closed on anything unknown. With `emergency=true`, purposes flagged care-related are allowed and reported as `emergency_override`, so care is never blocked on a consent screen.

## Decisions you should know about

- **Lawful basis is a setting per purpose.** Whether routine treatment rests on consent or a legitimate use is a legal call; the seed uses `legitimate_use_other` for treatment. Have a privacy lawyer sign off the defaults and the notice text. The seeded notices are placeholders.
- The CEO deck's "90 days for access, correction and erasure" is **not** assumed; the plan could only confirm 90 days for grievances.
- SQLite so it runs anywhere with no setup. The schema is plain SQL and ports to PostgreSQL; the append-only triggers become rules or revoked privileges, and row-level security goes on at that point.
- Use synthetic data only until a processing agreement is signed with a hospital.

## Tests

`.venv/bin/python -m pytest` (24 tests: ledger rules, tamper detection, retries and ordering after an outage, API auth, console auth and same-origin, assessment scoring).
