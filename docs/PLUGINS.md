# Plugging in your own APIs

There are two extension points. Neither needs a change to core code.

## 1. Delivery transports: how a consent change reaches a system

A hospital system might need an SMS, a message queue, a vendor's REST API or a database write instead of a plain webhook. Write a function and register it:

```python
# my_company/sms_transport.py
import httpx
from hospitalconsent import config
from hospitalconsent.transports import register_transport

def send(system, event, body, client):
    """Return normally on success. Raise on failure and the ledger retries with backoff."""
    r = client.post(
        "https://api.my-sms-provider.example/v1/optout",
        headers={"Authorization": f"Bearer {config.get('HDP_PLUGIN_SMS_TOKEN')}"},
        json={"patient": event["principal"], "purpose": event["purpose"], "action": event["action"]},
    )
    r.raise_for_status()

register_transport("sms", send)
```

Enable it and add a system in the console (**Register → Systems**) with transport `sms`:

```
HDP_PLUGINS=my_company.sms_transport
HDP_PLUGIN_SMS_TOKEN=...
```

What your function receives:

| Argument | Contents |
|---|---|
| `system` | `name`, `kind`, `webhook_url`, `secret` of the system row |
| `event` | `propagation_id`, `event_id`, `seq`, `principal` (UHID), `purpose` (code), `action` (`granted`/`withdrawn`), `at`, `hash` |
| `body` | the event as JSON bytes (what the webhook transport signs) |
| `client` | a shared `httpx.Client` with an 8 second timeout |

Rules:

- **Returning means "handed over"; it does not mean "done".** The change counts as complete only when the system acknowledges it, with `POST /api/v1/propagation/{id}/ack` using the system's own secret (shown on the register page). The dashboard flags deliveries with no acknowledgement after an hour.
- **Raise on any failure.** Retries back off from 1 minute to 1 hour, and after 6 attempts the item is marked failed and shown in red.
- **Delivery can repeat** (a retry after a timeout whose request actually arrived). Make your handler idempotent; `event_id` is a stable key.
- **Never put credentials in code.** Read them with `config.get("HDP_PLUGIN_<NAME>_<SETTING>")`, so they come from the environment or `.env`.
- A plugin that fails to import is reported at startup and skipped; the ledger still runs. A system whose transport is not loaded shows the reason on the Propagation page.
- Built in: `webhook` (HMAC-signed POST) and `pull` (the system calls `GET /api/v1/outbox`). Both names are reserved.

A runnable example is in `examples/log_transport.py` (`HDP_PLUGINS=examples.log_transport`).

## 2. API keys: how systems call the ledger

Each integration gets its own named, revocable key with the least scope it needs:

| Scope | Allows |
|---|---|
| `check` | `GET /api/v1/check`, reading consents, `GET /api/v1/ledger/verify` |
| `consent` | the above, plus recording grants and withdrawals, adding patients, triggering delivery |
| `admin` | everything |

```bash
python -m hospitalconsent.apikeys create "billing system" --scope check
python -m hospitalconsent.apikeys list
python -m hospitalconsent.apikeys revoke 3
```

or use **API keys** in the console. The key is shown once and only its SHA-256 is stored. `HDP_API_KEY` still works as an admin-scope key for bootstrapping, but named keys are the way to go.

Calling the check API from your system:

```bash
curl -H "Authorization: Bearer hdp_..." \
  "https://consent.example.org/api/v1/check?principal=UHID123&purpose=marketing_sms"
# {"allowed": false, "reason": "withdrawn", ...}
```

Treat anything other than `"allowed": true` as a no.
