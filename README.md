# Hospital consent ledger

[![tests](https://github.com/srivassid/hospital-consent/actions/workflows/test.yml/badge.svg)](https://github.com/srivassid/hospital-consent/actions/workflows/test.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A consent ledger for hospitals preparing for India's Digital Personal Data Protection Act (DPDP) 2023 and Rules 2025. It follows one thread end to end:

> **notice → consent (or another lawful basis) → withdrawal reaching every system → evidence an auditor can read**

Other hospital systems (HIS, CRM, billing, marketing tools) ask the ledger *"may I use this patient's data for this purpose right now?"* and are told when a patient withdraws, with proof that each system acknowledged it.

> **Not legal advice.** The lawful-basis defaults, the notice texts and the assessment questions are starting points written by the authors. Have a privacy lawyer review them before use. Use **synthetic data only** until you have a processing agreement with a hospital.

## Contents

1. [What it does](#1-what-it-does)
2. [Quick start](#2-quick-start)
3. [Core ideas](#3-core-ideas)
4. [Using the console](#4-using-the-console)
5. [Common workflows](#5-common-workflows)
6. [Connecting your systems](#6-connecting-your-systems)
7. [API reference](#7-api-reference)
8. [API keys](#8-api-keys)
9. [Plugins](#9-plugins)
10. [Configuration](#10-configuration)
11. [Security and deployment](#11-security-and-deployment)
12. [Evidence for auditors](#12-evidence-for-auditors)
13. [What is not built yet](#13-what-is-not-built-yet)
14. [Development](#14-development)

---

## 1. What it does

| Area | Features |
|---|---|
| **Gap assessment** | 23-question self-assessment across 9 areas. Weighted score, per-area scores, and a ranked list of gaps with a fix for each. |
| **Register** | Purposes with lawful basis, data categories and retention rule; the systems and vendors behind them; vendor agreement expiry; export as a CSV record of processing. |
| **Notices** | Versioned, per language, content-hashed and immutable. Every consent records the exact notice version the patient was shown. |
| **Consent** | Grant and withdraw per patient per purpose, with channel and actor. Current status is always derived from the latest event, never stored or overwritten. |
| **Children** | Date of birth check. Under 18 needs a recorded guardian with proof; marketing and tracking are refused outright; a list shows adults whose consent came from a guardian, to ask again. |
| **Emergencies** | Care-related purposes can proceed in an emergency without consent. Care is never blocked on a consent screen. |
| **Withdrawal propagation** | Each change is queued for every linked system, delivered by signed webhook, pull, or your own plugin, retried with backoff, and counted as done only when the system **acknowledges** it. |
| **Check API** | One call to ask whether a purpose may proceed. Fails closed. |
| **Evidence** | Append-only consent table and audit log enforced by the database, plus a SHA-256 hash chain you can verify at any time. |
| **API keys and plugins** | Named, scoped, revocable keys; delivery transports as plugins. |

## 2. Quick start

Requires Python 3.11+. No database server: it uses a SQLite file.

```bash
git clone https://github.com/srivassid/hospital-consent.git
cd hospital-consent
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'

cp .env.example .env            # then set HDP_ADMIN_PASSWORD in .env
.venv/bin/python -m hospitalconsent.seed --show-secret   # optional synthetic demo data
.venv/bin/uvicorn hospitalconsent.app:app --port 8000
```

Open <http://localhost:8000>. Your browser asks for a login:

- **Username:** anything. It is not checked; it is recorded in the audit trail as the person who acted, so use real names.
- **Password:** the value of `HDP_ADMIN_PASSWORD`. If you did not set one, a password is generated into `data/keys.json` the first time it is needed (`cat data/keys.json`).

Interactive API docs are at `/api/docs`.

### Try the demo: withdraw consent and watch a CRM stop

The seed data includes a mock CRM that receives webhooks. After seeding (the `--show-secret` flag prints the CRM's secret), start it in a second terminal:

```bash
CRM_SECRET=<secret printed by the seed> HDP_URL=http://127.0.0.1:8000 \
  .venv/bin/python -m hospitalconsent.mock_crm        # listens on 127.0.0.1:9001
```

Then in the console: **Patients → DEMO-0001**, click **Record consent** on `marketing_sms`, then **Withdraw**. Within about five seconds the CRM terminal prints `marketing ENABLED` and then `marketing STOPPED`, and the **Propagation** page shows both as *acked*.

What the seed creates:

| Purposes | Basis |
|---|---|
| `treatment` | legitimate use (care-related) |
| `emergency_care` | medical emergency (care-related) |
| `marketing_sms`, `research_deidentified`, `follow_up_reminders` | consent (marketing_sms is flagged marketing) |

Systems: **CRM** (webhook to `127.0.0.1:9001/hook`, linked to marketing and reminders) and **HIS** (pull, linked to marketing, research and reminders). Patients: `DEMO-0001` (adult) and `DEMO-0002` (child). One vendor with an agreement expiring 2027-03-31.

## 3. Core ideas

**Purpose.** Something you use patient data for ("appointment reminders"). Each has a code (`follow_up_reminders`), a lawful basis, data categories and a retention rule.

**Lawful basis.** One of:

| Basis | Meaning here |
|---|---|
| `consent` | Needs a recorded grant. Can be withdrawn. |
| `medical_emergency` | Allowed without consent. |
| `legal_obligation` | Allowed without consent. |
| `legitimate_use_other` | Allowed without consent. |

Whether routine treatment rests on consent or a legitimate use is a legal judgment, so it is a setting per purpose, not hard-coded.

**Consent event.** One row per grant or withdrawal: patient, purpose, notice version, guardian (if any), action, channel, actor, time, and the hash linking it to the previous event. Events are never updated or deleted. A patient's current status for a purpose is the latest event. Repeating the current state (granting twice) does nothing.

**Channel.** Where it was captured: `web`, `front_desk`, `otp_link`, `api` or `paper_scan`. Note that `otp_link` is only a label today: this project does not send OTPs ([section 13](#13-what-is-not-built-yet)).

**Notice version.** The exact text and language shown for a purpose, with a content hash. You cannot edit a published notice; publish a new version. A consent links to the version in force when it was given. If the patient's language has no notice, English is used, then any available version. Consent cannot be recorded for a purpose with no published notice.

**System.** Anything that holds or uses patient data (HIS, CRM, billing). You link each system to the purposes it handles. When consent for a linked purpose changes, the system is notified.

**Transport.** How a system is notified: `webhook` (signed HTTP POST), `pull` (the system fetches its own queue), or a plugin you add.

**Propagation.** One queued delivery per consent event per linked system. States:

| State | Meaning |
|---|---|
| `pending` | Waiting to be sent (or, for pull systems, to be fetched). |
| `delivered` | Sent, waiting for the system to acknowledge. Shown as **overdue** after an hour. |
| `acked` | The system confirmed it applied the change. This is the only "done". |
| `failed` | Gave up after 6 attempts. A system may still be using data after a withdrawal; fix it urgently. |

## 4. Using the console

Sign in at `/`. The top bar has seven pages.

### Overview
Counts, then **Evidence** (hash chain status, link to the audit trail, CSV export), **Withdrawal propagation** (counts by state, warnings for overdue and failed), and **Needs attention**:

- consent purposes with no published notice (consent cannot be captured for them);
- vendor agreements expiring within 60 days;
- adults whose consent came from a guardian and should be asked again.

### Register
- **Purposes table**: basis, data, retention, linked systems and vendors, notice languages with short hashes. A consent purpose with no notice shows a red "none".
- **Add a purpose**: code (lower-case, e.g. `marketing_sms`), name, lawful basis, data categories, retention days and rule. Tick *marketing or tracking* to make it unavailable for children; tick *care-related* to let it proceed in an emergency.
- **Publish a notice version**: pick the purpose and language code (`en`, `hi`, `ta`…) and paste the text.
- **Systems**: add with a name, kind, transport and (for webhook) URL. Each system gets a secret, shown in the table, used to verify webhook signatures and to call the ack and pull endpoints. **Link** a system to each purpose it should hear about.
- **Vendors**: name, the system they operate, agreement reference and expiry date.
- **Export as CSV** gives a record of processing: purpose, basis, data, retention, systems, vendors, notice languages and latest notice hash.

### Patients
Search by UHID or name. **Register a patient** with UHID (your hospital's patient ID), name, phone, date of birth and preferred notice language. Open a patient to see:

- **Per-purpose status** (allowed or not, and the reason) with **Record consent** or **Withdraw** buttons and a channel picker. Purposes that need no consent say so.
- **Guardians**: name, relation and the proof that was checked (for example "Aadhaar sighted + birth certificate"). Proof is required.
- **History**: every event with time, purpose, action, channel, who recorded it, the notice version and the hash.

### Propagation
Every queued delivery with system, event, state, attempts and the last error. **Deliver due items now** forces a delivery run; the background worker already runs every 5 seconds.

### Audit
The audit trail of staff and API actions (adding patients, recording consent, publishing notices, exporting, key changes), newest first, with the hash chain status. It cannot be edited or deleted.

### Gap assessment
Answer *yes / partial / no* to 23 questions about what happens **today**, grouped as: Notice; Consent and lawful basis; Withdrawal; Rights and grievance; Breach; Children; Data map and retention; Vendors; Governance and security. Unanswered counts as *no*. The report shows an overall weighted score out of 100, a bar per area, and the gaps ordered by seriousness (weight × shortfall), each with a suggested fix. Reports are saved and listed; **Print** gives a clean copy to hand to a hospital.

### API keys
Create, list and revoke keys; see [section 8](#8-api-keys).

## 5. Common workflows

### Set up a hospital
1. Run the **Gap assessment** with the hospital and save the report.
2. In **Register**, add one purpose for each real use of patient data, with the right basis. Keep marketing separate from treatment.
3. Publish a notice for every consent purpose, in each language your patients read.
4. Add each system, link it to its purposes, and add vendors with agreement expiry dates.
5. Create an API key per system that will call the ledger ([section 8](#8-api-keys)).

### Capture consent at the front desk
1. **Patients** → search, or **Register a patient** (enter date of birth).
2. Show the patient the notice, then click **Record consent** on the purpose with channel `front_desk`.
3. The status flips to *allowed* and the event is queued for every linked system.

### Handle a withdrawal
1. Open the patient and click **Withdraw** on the purpose (any channel, including `web`).
2. Open **Propagation** and watch each system's row go `pending` → `delivered` → `acked`.
3. If a row sticks at *overdue* or turns *failed*, contact that system's owner. The dashboard keeps flagging it until resolved.

### Register a child
1. Register the patient with their date of birth.
2. On the patient page, add a **Guardian** and record the proof checked.
3. Record consent: the guardian is attached automatically when you choose one.
4. Marketing or tracking purposes are refused for under-18s whatever the guardian says.
5. When the child turns 18, they appear under **Needs attention** so you can ask them directly.

A patient with **no date of birth** is treated as an adult, because the age cannot be checked. Always record it.

### Prepare for an audit
1. **Overview** shows the hash chain is intact; `GET /api/v1/ledger/verify` returns the same.
2. Export the **record of processing** from Register.
3. For one patient, the history on their page (or `GET /api/v1/consents/{ref}`) lists every event with the notice version hash.
4. The **Audit** page shows who did what. Keep it for at least a year.

## 6. Connecting your systems

A system can use the ledger in two ways. Most want both.

### A. Ask before using data (check API)
Before sending a marketing SMS, exporting for research, and so on:

```bash
curl -H "Authorization: Bearer hdp_..." \
  "http://localhost:8000/api/v1/check?principal=UHID123&purpose=marketing_sms"
```
```json
{"purpose": "marketing_sms", "basis": "consent", "allowed": false, "reason": "withdrawn",
 "event_hash": "62e3a8…", "as_of": "2026-12-14T11:06:54Z"}
```

Treat anything other than `"allowed": true` as a no. The `reason` is one of:

| `reason` | `allowed` | Meaning |
|---|---|---|
| `consent_granted` | true | Latest event is a grant. |
| `no_consent_needed` | true | The purpose rests on a non-consent basis. |
| `emergency_override` | true | You passed `emergency=true` and the purpose is care-related. `basis` is reported as `medical_emergency`. |
| `no_consent` | false | Never asked. |
| `withdrawn` | false | Patient withdrew. |
| `child_marketing_prohibited` | false | Patient is under 18 and the purpose is marketing/tracking. |
| `unknown_purpose`, `unknown_patient` | false | Fails closed. |

### B. Be told when consent changes
Use one of three delivery methods per system.

**Webhook.** The ledger POSTs JSON to your URL:

```json
{"propagation_id": 7, "event_id": 12, "seq": 12, "principal": "UHID123",
 "purpose": "marketing_sms", "action": "withdrawn", "at": "2026-12-14T11:06:54Z", "hash": "62e3a8…"}
```

The header `X-HDP-Signature` is the HMAC-SHA256 (hex) of the raw request body using the **system's secret**. Verify it before acting:

```python
import hmac, hashlib
expected = hmac.new(SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
if not hmac.compare_digest(expected, request.headers["x-hdp-signature"]):
    reject()
```

Return any 2xx to say "received", apply the change, then **acknowledge**:

```bash
curl -X POST -H "Authorization: Bearer <system secret>" http://localhost:8000/api/v1/propagation/7/ack
```

Failed deliveries (network error or non-2xx) are retried after 1 minute, then 2, 4, 8, … up to an hour, and marked failed after 6 attempts. Delivery is **at least once**, so make your handler idempotent; `event_id` is a stable key. Events are delivered oldest first.

**Pull.** For systems that cannot receive webhooks. Poll `GET /api/v1/outbox` with the system secret; it returns pending items (same payload as above) and marks them delivered. Acknowledge each one as above.

**Plugin.** Anything else: SMS, a queue, a vendor API. See [section 9](#9-plugins).

`mock_crm.py` is a complete small example of a webhook receiver.

## 7. API reference

Base path `/api/v1`. Send `Authorization: Bearer <key>`. Errors are JSON `{"detail": "..."}`: **401** missing or bad key, **403** key lacks the scope, **404** unknown patient or purpose, **409** duplicate, **422** a rule refused the request (the message says which).

| Method and path | Scope | Purpose |
|---|---|---|
| `GET /check?principal=&purpose=[&emergency=true]` | check | May this purpose proceed for this patient now? |
| `GET /consents/{principal}` | check | Every event for a patient, with notice hash. |
| `GET /ledger/verify` | check | Recompute the whole hash chain. |
| `POST /principals` | consent | Add a patient. |
| `POST /consents` | consent | Record a grant or withdrawal. |
| `POST /propagation/run` | consent | Attempt due deliveries now. |
| `GET /outbox` | system secret | Pull pending changes. |
| `POST /propagation/{id}/ack` | system secret | Acknowledge a change. |

`principal` is the hospital's patient ID (UHID); `purpose` is the purpose code.

**Add a patient**
```bash
curl -X POST -H "Authorization: Bearer hdp_..." -H "Content-Type: application/json" \
  -d '{"ref":"UHID123","name":"A Patient","phone":"0000000000","dob":"1985-04-12","language":"hi"}' \
  http://localhost:8000/api/v1/principals
```

**Record a grant or withdrawal**
```bash
curl -X POST -H "Authorization: Bearer hdp_..." -H "Content-Type: application/json" \
  -d '{"principal":"UHID123","purpose":"marketing_sms","action":"granted","channel":"front_desk","actor":"desk-3"}' \
  http://localhost:8000/api/v1/consents
```
```json
{"created": true, "seq": 1, "action": "granted", "hash": "f550a0…", "at": "2026-12-14T11:06:47Z"}
```
`action` is `granted` or `withdrawn`. `channel` defaults to `api`. For a child, add `"representative_id": <guardian id>`. `created: false` means the patient was already in that state. Refused with 422: withdrawing with no consent on record, a purpose that does not rest on consent, a child without a guardian, marketing for a child, or a purpose with no published notice.

**Verify the chain**
```bash
curl -H "Authorization: Bearer hdp_..." http://localhost:8000/api/v1/ledger/verify
# {"ok": true, "events": 12, "head": "62e3a8…"}   or   {"ok": false, "broken_at": 5, "why": "hash mismatch"}
```

## 8. API keys

Give each integration its own key with the least scope it needs, so one can be revoked without breaking the others.

| Scope | Allows |
|---|---|
| `check` | Ask whether a purpose may proceed; read records; verify the chain. |
| `consent` | The above, plus record grants and withdrawals, add patients, trigger delivery. |
| `admin` | Everything. |

Create them in the console (**API keys**) or on the command line:

```bash
.venv/bin/python -m hospitalconsent.apikeys create "billing system" --scope check
.venv/bin/python -m hospitalconsent.apikeys list
.venv/bin/python -m hospitalconsent.apikeys revoke 3
```

A key looks like `hdp_…`. It is shown **once**; only its SHA-256 is stored, so a leaked database does not leak the keys. The list shows each key's prefix, scope and last use. `HDP_API_KEY` in the environment still works as an admin key for bootstrapping, but named keys are better.

## 9. Plugins

Delivery to a system is a plugin point. To notify a system some other way, write a function and register it:

```python
# my_company/sms_transport.py
from hospitalconsent import config
from hospitalconsent.transports import register_transport

def send(system, event, body, client):
    r = client.post("https://sms.example/optout",
                    headers={"Authorization": f"Bearer {config.get('HDP_PLUGIN_SMS_TOKEN')}"},
                    json={"patient": event["principal"], "purpose": event["purpose"], "action": event["action"]})
    r.raise_for_status()          # raise on failure and the ledger retries

register_transport("sms", send)
```

```
HDP_PLUGINS=my_company.sms_transport
HDP_PLUGIN_SMS_TOKEN=...
```

Then add a system in **Register** with transport `sms`. Returning means "handed over"; the change counts as done only when the system acknowledges it. A plugin that fails to load is skipped with a message and does not stop the ledger. The full guide, with the arguments your function receives and the rules to follow, is in **[docs/PLUGINS.md](docs/PLUGINS.md)**; a runnable example is `examples/log_transport.py`.

## 10. Configuration

Set these as environment variables or in a `.env` file (copy `.env.example`). Real environment variables win over `.env`.

| Variable | Default | Purpose |
|---|---|---|
| `HDP_ADMIN_PASSWORD` | generated into `data/keys.json` | Console password. Set your own for anything but local trials. |
| `HDP_DB` | `data/hdp.sqlite` | Path to the SQLite database. |
| `HDP_API_KEY` | unset | Optional admin-scope bootstrap key. |
| `HDP_PLUGINS` | unset | Comma-separated plugin modules to load at startup. |
| `HDP_PLUGIN_*` | unset | Settings and credentials for your plugins, read with `config.get()`. |

Built-in limits in `hospitalconsent/config.py`: `MAX_ATTEMPTS = 6` deliveries before a change is marked failed, and `ACK_OVERDUE_SECONDS = 3600` before a delivered change is flagged for no acknowledgement.

## 11. Security and deployment

- **Serve it over HTTPS.** The console uses HTTP Basic authentication and API keys travel in a header, so put it behind a TLS reverse proxy (nginx, Caddy) and never expose plain HTTP.
- **Cross-site protection.** Console form posts are accepted only from the same site.
- **Keys** are stored as hashes. **System secrets** must be kept to sign webhooks, so they are stored as-is and shown to console users; treat console access as privileged.
- **CSV export** neutralises spreadsheet formulas.
- **Run one server process.** The background worker lives in the app process; running several would deliver each change more than once (handlers should be idempotent anyway).
- **Back up** `data/hdp.sqlite`. It holds the evidence. Keep logs and records at least a year.
- Example run for a server: `uvicorn hospitalconsent.app:app --host 127.0.0.1 --port 8000` behind the proxy.
- The schema is plain SQL and ports to PostgreSQL. If you move, replace the append-only triggers with rules or revoked privileges and add row-level security.

## 12. Evidence for auditors

| Claim | How it is shown |
|---|---|
| Who consented to what, when, and on which notice | Consent events with notice version hash; `GET /consents/{ref}`. |
| Consent history was not altered | Database triggers refuse updates and deletes; hash chain verified at `/ledger/verify`. Editing any past event breaks every later hash. |
| Notice text at the time | Notices are immutable; the event links the exact version. |
| Withdrawal reached every system | Propagation rows, with acknowledgement time per system. |
| Staff actions | Append-only audit trail. |
| What is processed, why and for how long | Register and CSV record of processing. |
| Children protected | Guardian proof on record; marketing refused; re-check list at 18. |

The hash chain proves *internal* consistency. Someone with full control of the database file could rebuild the whole chain, so for stronger assurance periodically store the chain head (`/ledger/verify`) somewhere outside the server.

## 13. What is not built yet

This is the first slice of a larger plan (stages 1 to 4 below). Not built:

- patient-facing consent widget, OTP sending and verification (the `otp_link` channel is a label only)
- rights requests (access, correction, erasure) with deadlines, and retention rules that block erasure
- breach incident log with the separate 6-hour CERT-In, Board and 72-hour clocks
- data discovery scanner and the website check for cookies and trackers
- HL7 v2 / FHIR adapters, bulk notice campaigns for past patients
- PostgreSQL, a React front end, Docker packaging

| Stage | Status |
|---|---|
| 1. Assessment kit (questionnaire) | built |
| 2. Register | built |
| 3. Consent and notice | built (no patient-facing widget or OTP) |
| 4. Withdrawal propagation | built |
| 5. Rights and breach | not started |
| 6. Discovery scanner | not started |

## 14. Development

```bash
.venv/bin/python -m pytest        # 40 tests
```

```
hospitalconsent/
  app.py          FastAPI app and startup
  api.py          REST API and key-scope checks
  console.py      staff console routes
  ledger.py       consent events, hash chain, check logic, children rules
  worker.py       outbox delivery, retries
  transports.py   delivery plugins and built-in webhook
  apikeys.py      key creation, verification, CLI
  assessment.py   the 23 questions and scoring
  db.py           schema and append-only triggers
  config.py       settings and .env loading
  seed.py         synthetic demo data
  mock_crm.py     demo webhook receiver
  templates/      console pages
examples/         example plugin
docs/PLUGINS.md   plugin guide
tests/
```

Contributions are welcome: open an issue or a pull request, with tests for any behaviour you change. Keep consent records append-only, and keep checks failing closed.

## License

[MIT](LICENSE)
