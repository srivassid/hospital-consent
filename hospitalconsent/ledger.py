"""Consent ledger: append-only events, hash chain, current status derived from the latest event,
and an outbox row per downstream system in the same transaction."""
import hashlib
import json
import secrets
import sqlite3
from datetime import date, datetime, timezone

GENESIS = "0" * 64
CHANNELS = {"web", "front_desk", "otp_link", "api", "paper_scan"}


class LedgerError(ValueError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hash(prev: str, e: dict) -> str:
    body = json.dumps(e, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((prev + body).encode()).hexdigest()


def _event_fields(row) -> dict:
    return {k: row[k] for k in ("seq", "principal_id", "purpose_id", "notice_id", "representative_id",
                                "action", "channel", "actor", "at")}


def age(dob: str | None, today: date | None = None) -> int | None:
    if not dob:
        return None
    d = date.fromisoformat(dob)
    t = today or date.today()
    return t.year - d.year - ((t.month, t.day) < (d.month, d.day))


def is_minor(p) -> bool:
    a = age(p["dob"])
    return a is not None and a < 18


# ---- notices -------------------------------------------------------------------------------

def publish_notice(c, purpose_id: int, language: str, text: str) -> int:
    text = text.strip()
    if not text:
        raise LedgerError("Notice text is empty")
    h = hashlib.sha256(text.encode()).hexdigest()
    cur = c.execute("INSERT INTO notice_version(purpose_id, language, text, content_hash) VALUES (?,?,?,?)",
                    (purpose_id, language, text, h))
    return cur.lastrowid


def current_notice(c, purpose_id: int, language: str = "en"):
    for lang in (language, "en"):
        r = c.execute("SELECT * FROM notice_version WHERE purpose_id=? AND language=? ORDER BY id DESC LIMIT 1",
                      (purpose_id, lang)).fetchone()
        if r:
            return r
    return c.execute("SELECT * FROM notice_version WHERE purpose_id=? ORDER BY id DESC LIMIT 1",
                     (purpose_id,)).fetchone()


# ---- events --------------------------------------------------------------------------------

def status(c, principal_id: int, purpose_id: int):
    """Latest event for the pair, or None. Never stored, always derived."""
    return c.execute("SELECT * FROM consent_event WHERE principal_id=? AND purpose_id=? ORDER BY seq DESC LIMIT 1",
                     (principal_id, purpose_id)).fetchone()


def record(c: sqlite3.Connection, principal_id: int, purpose_id: int, action: str, channel: str,
           actor: str, representative_id: int | None = None) -> tuple[sqlite3.Row, bool]:
    """Append a grant or withdrawal. Returns (event, created). Repeating the current state is a no-op."""
    if action not in ("granted", "withdrawn"):
        raise LedgerError("action must be 'granted' or 'withdrawn'")
    if channel not in CHANNELS:
        raise LedgerError(f"channel must be one of {sorted(CHANNELS)}")
    c.execute("BEGIN IMMEDIATE")
    try:
        p = c.execute("SELECT * FROM principal WHERE id=?", (principal_id,)).fetchone()
        pu = c.execute("SELECT * FROM purpose WHERE id=?", (purpose_id,)).fetchone()
        if not p or not pu:
            raise LedgerError("Unknown patient or purpose")
        if pu["basis"] != "consent":
            raise LedgerError(f"'{pu['code']}' rests on {pu['basis']}, not consent; nothing to record")
        cur = status(c, principal_id, purpose_id)
        if cur and cur["action"] == action:
            c.execute("COMMIT")
            return cur, False
        if action == "withdrawn" and not cur:
            raise LedgerError("No consent on record to withdraw")
        notice_id = None
        if action == "granted":
            if is_minor(p):
                if pu["is_marketing"]:
                    raise LedgerError("Marketing or tracking cannot be consented to for a child")
                rep = c.execute("SELECT * FROM representative WHERE id=? AND principal_id=?",
                                (representative_id, principal_id)).fetchone() if representative_id else None
                if not rep:
                    raise LedgerError("Patient is under 18: a verified guardian is required")
            n = current_notice(c, purpose_id, p["language"])
            if not n:
                raise LedgerError("Publish a notice for this purpose before capturing consent")
            notice_id = n["id"]
        elif cur:
            notice_id = cur["notice_id"]
        last = c.execute("SELECT seq, hash FROM consent_event ORDER BY seq DESC LIMIT 1").fetchone()
        seq, prev = (last["seq"] + 1, last["hash"]) if last else (1, GENESIS)
        e = dict(seq=seq, principal_id=principal_id, purpose_id=purpose_id, notice_id=notice_id,
                 representative_id=representative_id, action=action, channel=channel, actor=actor, at=now())
        cur2 = c.execute(
            "INSERT INTO consent_event(seq,principal_id,purpose_id,notice_id,representative_id,action,channel,actor,at,prev_hash,hash)"
            " VALUES (:seq,:principal_id,:purpose_id,:notice_id,:representative_id,:action,:channel,:actor,:at,:prev,:hash)",
            {**e, "prev": prev, "hash": _hash(prev, e)})
        eid = cur2.lastrowid
        c.execute("INSERT INTO propagation(event_id, system_id, next_attempt) "
                  "SELECT ?, system_id, ? FROM system_purpose WHERE purpose_id=?", (eid, now(), purpose_id))
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    return c.execute("SELECT * FROM consent_event WHERE id=?", (eid,)).fetchone(), True


def verify_chain(c) -> dict:
    """Recompute every hash. Reports the first break, if any."""
    prev, n = GENESIS, 0
    for r in c.execute("SELECT * FROM consent_event ORDER BY seq"):
        n += 1
        if r["seq"] != n:
            return {"ok": False, "events": n, "broken_at": r["seq"], "why": "sequence gap"}
        if r["prev_hash"] != prev or r["hash"] != _hash(prev, _event_fields(r)):
            return {"ok": False, "events": n, "broken_at": r["seq"], "why": "hash mismatch"}
        prev = r["hash"]
    return {"ok": True, "events": n, "head": prev}


# ---- the check API -------------------------------------------------------------------------

def check(c, principal_ref: str, purpose_code: str, emergency: bool = False) -> dict:
    """May this purpose proceed for this patient right now? Fails closed."""
    pu = c.execute("SELECT * FROM purpose WHERE code=?", (purpose_code,)).fetchone()
    p = c.execute("SELECT * FROM principal WHERE ref=?", (principal_ref,)).fetchone()
    if not pu:
        return {"allowed": False, "reason": "unknown_purpose"}
    if not p:
        return {"allowed": False, "reason": "unknown_patient"}
    out = {"purpose": purpose_code, "basis": pu["basis"]}
    if pu["basis"] != "consent":
        return {**out, "allowed": True, "reason": "no_consent_needed"}
    if is_minor(p) and pu["is_marketing"]:
        return {**out, "allowed": False, "reason": "child_marketing_prohibited"}
    ev = status(c, p["id"], pu["id"])
    if ev and ev["action"] == "granted":
        return {**out, "allowed": True, "reason": "consent_granted", "event_hash": ev["hash"], "as_of": ev["at"]}
    if emergency and pu["care_related"]:
        # Emergency care is never blocked on a consent screen.
        return {**out, "allowed": True, "basis": "medical_emergency", "reason": "emergency_override"}
    return {**out, "allowed": False, "reason": "withdrawn" if ev else "no_consent",
            **({"event_hash": ev["hash"], "as_of": ev["at"]} if ev else {})}


def new_secret() -> str:
    return secrets.token_urlsafe(24)


def reconsent_due(c) -> list:
    """Adults whose current consent was given by a guardian when they were a child: re-check at 18."""
    out = []
    for p in c.execute("SELECT * FROM principal WHERE dob IS NOT NULL"):
        if is_minor(p):
            continue
        n = c.execute("""SELECT COUNT(*) FROM (SELECT purpose_id, MAX(seq) s FROM consent_event WHERE principal_id=? GROUP BY purpose_id) m
                         JOIN consent_event e ON e.purpose_id=m.purpose_id AND e.seq=m.s
                         WHERE e.action='granted' AND e.representative_id IS NOT NULL""", (p["id"],)).fetchone()[0]
        if n:
            out.append({"ref": p["ref"], "name": p["name"], "purposes": n})
    return out
