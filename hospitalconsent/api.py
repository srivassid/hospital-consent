"""REST API for hospital systems. Bearer HDP_API_KEY for the hospital side; a system's own secret for ack/pull."""
import hmac

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from . import apikeys, db, ledger, worker

router = APIRouter(prefix="/api/v1")


def conn():
    c = db.connect()
    try:
        yield c
    finally:
        c.close()


def _bearer(h: str | None) -> str:
    return (h or "").removeprefix("Bearer ").strip()


def need(scope: str):
    """Dependency: require a live API key with at least this scope."""
    def dep(authorization: str | None = Header(None), c=Depends(conn)):
        key = apikeys.verify(c, _bearer(authorization))
        if not key:
            raise HTTPException(401, "Bad or missing API key", headers={"WWW-Authenticate": "Bearer"})
        if not apikeys.allows(key["scope"], scope):
            raise HTTPException(403, f"This key's scope ({key['scope']}) cannot do that; needs '{scope}'")
        return key
    return dep


def system_auth(authorization: str | None = Header(None), c=Depends(conn)):
    tok = _bearer(authorization)
    for s in c.execute("SELECT * FROM system"):
        if tok and hmac.compare_digest(tok, s["secret"]):
            return s
    raise HTTPException(401, "Bad or missing system secret", headers={"WWW-Authenticate": "Bearer"})


class PrincipalIn(BaseModel):
    ref: str
    name: str
    phone: str | None = None
    dob: str | None = None
    language: str = "en"


class ConsentIn(BaseModel):
    principal: str
    purpose: str
    action: str
    channel: str = "api"
    actor: str = "api"
    representative_id: int | None = None


def _ids(c, principal: str, purpose: str):
    p = c.execute("SELECT id FROM principal WHERE ref=?", (principal,)).fetchone()
    pu = c.execute("SELECT id FROM purpose WHERE code=?", (purpose,)).fetchone()
    if not p or not pu:
        raise HTTPException(404, "Unknown patient or purpose")
    return p["id"], pu["id"]


@router.get("/check", dependencies=[Depends(need("check"))])
def check(principal: str, purpose: str, emergency: bool = False, c=Depends(conn)):
    return ledger.check(c, principal, purpose, emergency)


@router.post("/principals", status_code=201, dependencies=[Depends(need("consent"))])
def add_principal(body: PrincipalIn, c=Depends(conn)):
    try:
        c.execute("INSERT INTO principal(ref,name,phone,dob,language) VALUES (?,?,?,?,?)",
                  (body.ref, body.name, body.phone, body.dob, body.language))
    except Exception as e:
        raise HTTPException(409, f"Could not add patient: {e}")
    db.audit(c, "api", "principal.add", body.ref)
    return {"ref": body.ref}


@router.post("/consents", dependencies=[Depends(need("consent"))])
def record_consent(body: ConsentIn, c=Depends(conn)):
    pid, uid = _ids(c, body.principal, body.purpose)
    try:
        ev, created = ledger.record(c, pid, uid, body.action, body.channel, body.actor, body.representative_id)
    except ledger.LedgerError as e:
        raise HTTPException(422, str(e))
    if created:
        db.audit(c, body.actor, f"consent.{body.action}", f"{body.principal}/{body.purpose} seq={ev['seq']}")
    return {"created": created, "seq": ev["seq"], "action": ev["action"], "hash": ev["hash"], "at": ev["at"]}


@router.get("/consents/{principal}", dependencies=[Depends(need("check"))])
def list_consents(principal: str, c=Depends(conn)):
    p = c.execute("SELECT id FROM principal WHERE ref=?", (principal,)).fetchone()
    if not p:
        raise HTTPException(404, "Unknown patient")
    return [dict(r) for r in c.execute(
        """SELECT e.seq, pu.code AS purpose, e.action, e.channel, e.actor, e.at, e.hash, n.content_hash AS notice_hash
           FROM consent_event e JOIN purpose pu ON pu.id=e.purpose_id LEFT JOIN notice_version n ON n.id=e.notice_id
           WHERE e.principal_id=? ORDER BY e.seq""", (p["id"],))]


@router.get("/ledger/verify", dependencies=[Depends(need("check"))])
def verify(c=Depends(conn)):
    return ledger.verify_chain(c)


@router.post("/propagation/run", dependencies=[Depends(need("consent"))])
def run_now(c=Depends(conn)):
    return worker.deliver_due(c)


@router.get("/outbox")
def outbox(system=Depends(system_auth), c=Depends(conn)):
    """Pull model for systems that cannot receive webhooks. Items are marked delivered; ack each one."""
    rows = c.execute("SELECT * FROM propagation WHERE system_id=? AND status='pending' ORDER BY id LIMIT 100",
                     (system["id"],)).fetchall()
    out = [worker.payload(c, r) for r in rows]
    for r in rows:
        c.execute("UPDATE propagation SET status='delivered', attempts=attempts+1, delivered_at=? WHERE id=?",
                  (ledger.now(), r["id"]))
    return out


@router.post("/propagation/{pid}/ack")
def ack(pid: int, system=Depends(system_auth), c=Depends(conn)):
    r = c.execute("SELECT * FROM propagation WHERE id=? AND system_id=?", (pid, system["id"])).fetchone()
    if not r:
        raise HTTPException(404, "No such propagation for this system")
    c.execute("UPDATE propagation SET status='acked', acked_at=? WHERE id=? AND status!='acked'", (ledger.now(), pid))
    return {"id": pid, "status": "acked"}
