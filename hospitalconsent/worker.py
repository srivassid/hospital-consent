"""Outbox delivery: signed webhooks with retries and backoff; systems then acknowledge."""
import hashlib
import hmac
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx

from . import config, db
from .ledger import now


def payload(c, prop) -> dict:
    e = c.execute("""SELECT e.*, p.ref AS principal_ref, pu.code AS purpose_code FROM consent_event e
                     JOIN principal p ON p.id=e.principal_id JOIN purpose pu ON pu.id=e.purpose_id
                     WHERE e.id=?""", (prop["event_id"],)).fetchone()
    return {"propagation_id": prop["id"], "event_id": e["id"], "seq": e["seq"], "principal": e["principal_ref"],
            "purpose": e["purpose_code"], "action": e["action"], "at": e["at"], "hash": e["hash"]}


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _later(attempts: int) -> str:
    secs = min(30 * 2 ** attempts, 3600)
    return (datetime.now(timezone.utc) + timedelta(seconds=secs)).strftime("%Y-%m-%dT%H:%M:%SZ")


def deliver_due(c, client: httpx.Client | None = None) -> dict:
    """Try every due webhook delivery once. Pull-only systems (no webhook_url) are left for /outbox."""
    own = client is None
    client = client or httpx.Client(timeout=8)
    stats = {"delivered": 0, "retry": 0, "failed": 0}
    try:
        rows = c.execute("""SELECT pr.*, s.webhook_url, s.secret FROM propagation pr JOIN system s ON s.id=pr.system_id
                            WHERE pr.status='pending' AND s.webhook_url IS NOT NULL AND s.webhook_url!=''
                            AND pr.next_attempt<=? ORDER BY pr.id""", (now(),)).fetchall()
        for r in rows:
            body = json.dumps(payload(c, r), sort_keys=True).encode()
            try:
                resp = client.post(r["webhook_url"], content=body, headers={
                    "Content-Type": "application/json", "X-HDP-Signature": sign(r["secret"], body)})
                resp.raise_for_status()
            except Exception as exc:  # network error or non-2xx
                n = r["attempts"] + 1
                if n >= config.MAX_ATTEMPTS:
                    c.execute("UPDATE propagation SET status='failed', attempts=?, last_error=? WHERE id=?",
                              (n, str(exc)[:300], r["id"]))
                    stats["failed"] += 1
                else:
                    c.execute("UPDATE propagation SET attempts=?, next_attempt=?, last_error=? WHERE id=?",
                              (n, _later(n), str(exc)[:300], r["id"]))
                    stats["retry"] += 1
                continue
            # A fast system may already have acknowledged; never move an acked row backwards.
            c.execute("UPDATE propagation SET status=CASE WHEN status='pending' THEN 'delivered' ELSE status END, "
                      "attempts=attempts+1, delivered_at=?, last_error=NULL WHERE id=?", (now(), r["id"]))
            stats["delivered"] += 1
    finally:
        if own:
            client.close()
    return stats


def start_background(interval: float = 5.0) -> threading.Thread:
    def loop():
        while True:
            try:
                c = db.connect()
                deliver_due(c)
                c.close()
            except Exception:
                pass
            time.sleep(interval)
    t = threading.Thread(target=loop, daemon=True, name="hdp-outbox")
    t.start()
    return t
