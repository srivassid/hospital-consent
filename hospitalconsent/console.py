"""Staff console: register, patients and consent, propagation, audit, assessment. HTTP Basic, same-origin POSTs."""
import csv
import hmac
import io
import json
import secrets
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from . import apikeys, assessment as asm, config, db, ledger, transports, worker

router = APIRouter()
tpl = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
basic = HTTPBasic()


def staff(cred: HTTPBasicCredentials = Depends(basic)) -> str:
    if not hmac.compare_digest(cred.password.encode(), config.admin_password().encode()):
        raise HTTPException(401, "Sign in", headers={"WWW-Authenticate": 'Basic realm="Consent console"'})
    return cred.username[:40] or "staff"


def conn():
    c = db.connect()
    try:
        yield c
    finally:
        c.close()


def same_origin(request: Request):
    """Browsers resend Basic credentials on cross-site form posts, so POSTs must come from this site."""
    src = request.headers.get("origin") or request.headers.get("referer")
    if src and urlparse(src).netloc != request.headers.get("host"):
        raise HTTPException(403, "Cross-site request refused")


def page(request, name, user, **ctx):
    return tpl.TemplateResponse(request, name, {"user": user, **ctx})


def back(url, msg=None, err=None):
    q = (f"?msg={quote(msg)}" if msg else f"?err={quote(err)}" if err else "")
    return RedirectResponse(url + q, status_code=303)


def _cell(v) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


# ---- dashboard -----------------------------------------------------------------------------

@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, user=Depends(staff), c=Depends(conn)):
    counts = {k: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for k, t in
              [("patients", "principal"), ("purposes", "purpose"), ("systems", "system"), ("events", "consent_event")]}
    prop = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM propagation GROUP BY status")}
    overdue = c.execute("""SELECT COUNT(*) FROM propagation WHERE status='delivered'
                           AND delivered_at < strftime('%Y-%m-%dT%H:%M:%SZ','now', ?)""",
                        (f"-{config.ACK_OVERDUE_SECONDS} seconds",)).fetchone()[0]
    no_notice = [r["code"] for r in c.execute(
        "SELECT code FROM purpose WHERE basis='consent' AND id NOT IN (SELECT purpose_id FROM notice_version)")]
    expiring = c.execute("SELECT v.name, v.agreement_expiry FROM vendor v WHERE agreement_expiry IS NOT NULL "
                         "AND agreement_expiry < date('now','+60 days') ORDER BY agreement_expiry").fetchall()
    return page(request, "dashboard.html", user, counts=counts, prop=prop, overdue=overdue, no_notice=no_notice,
                chain=ledger.verify_chain(c), expiring=expiring, reconsent=ledger.reconsent_due(c),
                msg=request.query_params.get("msg"), err=request.query_params.get("err"))


# ---- register ------------------------------------------------------------------------------

def _register_rows(c):
    purposes = c.execute("SELECT * FROM purpose ORDER BY code").fetchall()
    rows = []
    for p in purposes:
        rows.append({"p": p,
                     "systems": [r["name"] for r in c.execute(
                         "SELECT s.name FROM system s JOIN system_purpose sp ON sp.system_id=s.id WHERE sp.purpose_id=?", (p["id"],))],
                     "vendors": [r["name"] for r in c.execute(
                         "SELECT DISTINCT v.name FROM vendor v JOIN system_purpose sp ON sp.system_id=v.system_id WHERE sp.purpose_id=?", (p["id"],))],
                     "notices": c.execute("SELECT language, content_hash, created_at FROM notice_version WHERE purpose_id=? ORDER BY id DESC", (p["id"],)).fetchall()})
    return rows


@router.get("/register", response_class=HTMLResponse)
def register(request: Request, user=Depends(staff), c=Depends(conn)):
    return page(request, "register.html", user, rows=_register_rows(c),
                systems=c.execute("SELECT * FROM system ORDER BY name").fetchall(),
                purposes=c.execute("SELECT id, code FROM purpose ORDER BY code").fetchall(), transports=transports.names(),
                vendors=c.execute("SELECT v.*, s.name AS system FROM vendor v LEFT JOIN system s ON s.id=v.system_id ORDER BY v.name").fetchall(),
                msg=request.query_params.get("msg"), err=request.query_params.get("err"))


@router.get("/register/ropa.csv")
def ropa(user=Depends(staff), c=Depends(conn)):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["purpose", "name", "lawful_basis", "data_categories", "retention_days", "retention_rule",
                "systems", "vendors", "marketing", "notice_languages", "latest_notice_hash"])
    for r in _register_rows(c):
        p = r["p"]
        w.writerow([_cell(x) for x in [p["code"], p["name"], p["basis"], p["data_categories"], p["retention_days"],
                                        p["retention_rule"], "; ".join(r["systems"]), "; ".join(r["vendors"]),
                                        "yes" if p["is_marketing"] else "no",
                                        "; ".join(sorted({n["language"] for n in r["notices"]})),
                                        r["notices"][0]["content_hash"] if r["notices"] else ""]])
    db.audit(c, user, "ropa.export")
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="record-of-processing.csv"'})


@router.post("/register/purpose", dependencies=[Depends(same_origin)])
def add_purpose(code: str = Form(...), name: str = Form(...), basis: str = Form(...), data_categories: str = Form(""),
                retention_days: str = Form(""), retention_rule: str = Form(""), is_marketing: str = Form(""),
                care_related: str = Form(""), user=Depends(staff), c=Depends(conn)):
    try:
        c.execute("INSERT INTO purpose(code,name,basis,data_categories,retention_days,retention_rule,is_marketing,care_related)"
                  " VALUES (?,?,?,?,?,?,?,?)", (code.strip().lower(), name.strip(), basis, data_categories.strip(),
                                                 int(retention_days) if retention_days.strip() else None,
                                                 retention_rule.strip(), int(bool(is_marketing)), int(bool(care_related))))
    except Exception as e:
        return back("/register", err=f"Could not add purpose: {e}")
    db.audit(c, user, "purpose.add", code)
    return back("/register", msg=f"Purpose {code} added")


@router.post("/register/notice", dependencies=[Depends(same_origin)])
def add_notice(purpose_id: int = Form(...), language: str = Form("en"), text: str = Form(...),
               user=Depends(staff), c=Depends(conn)):
    try:
        nid = ledger.publish_notice(c, purpose_id, language.strip().lower() or "en", text)
    except ledger.LedgerError as e:
        return back("/register", err=str(e))
    db.audit(c, user, "notice.publish", f"purpose={purpose_id} lang={language} id={nid}")
    return back("/register", msg="Notice version published")


@router.post("/register/system", dependencies=[Depends(same_origin)])
def add_system(name: str = Form(...), kind: str = Form("internal"), transport: str = Form("webhook"),
               webhook_url: str = Form(""), user=Depends(staff), c=Depends(conn)):
    url = webhook_url.strip()
    if transport not in transports.names():
        return back("/register", err=f"Unknown transport '{transport}'. Loaded: {', '.join(transports.names())}")
    if transport == "webhook" and urlparse(url).scheme not in ("http", "https"):
        return back("/register", err="The webhook transport needs a URL starting with http:// or https://")
    try:
        c.execute("INSERT INTO system(name,kind,transport,webhook_url,secret) VALUES (?,?,?,?,?)",
                  (name.strip(), kind.strip() or "internal", transport, url or None, ledger.new_secret()))
    except Exception as e:
        return back("/register", err=f"Could not add system: {e}")
    db.audit(c, user, "system.add", f"{name} transport={transport}")
    return back("/register", msg="System added. Its secret is shown on the register page.")


@router.post("/register/link", dependencies=[Depends(same_origin)])
def link(system_id: int = Form(...), purpose_id: int = Form(...), user=Depends(staff), c=Depends(conn)):
    c.execute("INSERT OR IGNORE INTO system_purpose VALUES (?,?)", (system_id, purpose_id))
    db.audit(c, user, "system.link", f"system={system_id} purpose={purpose_id}")
    return back("/register", msg="Linked. This system now receives that purpose's consent changes.")


@router.post("/register/vendor", dependencies=[Depends(same_origin)])
def add_vendor(name: str = Form(...), system_id: str = Form(""), agreement_ref: str = Form(""),
               agreement_expiry: str = Form(""), user=Depends(staff), c=Depends(conn)):
    c.execute("INSERT INTO vendor(name,system_id,agreement_ref,agreement_expiry) VALUES (?,?,?,?)",
              (name.strip(), int(system_id) if system_id else None, agreement_ref.strip(), agreement_expiry.strip() or None))
    db.audit(c, user, "vendor.add", name)
    return back("/register", msg="Vendor added")


# ---- patients and consent ------------------------------------------------------------------

@router.get("/patients", response_class=HTMLResponse)
def patients(request: Request, q: str = "", user=Depends(staff), c=Depends(conn)):
    rows = c.execute("SELECT * FROM principal WHERE ref LIKE ? OR name LIKE ? ORDER BY id DESC LIMIT 100",
                     (f"%{q}%", f"%{q}%")).fetchall()
    return page(request, "patients.html", user, rows=rows, q=q, msg=request.query_params.get("msg"),
                err=request.query_params.get("err"), age=ledger.age)


@router.post("/patients", dependencies=[Depends(same_origin)])
def add_patient(ref: str = Form(...), name: str = Form(...), phone: str = Form(""), dob: str = Form(""),
                language: str = Form("en"), user=Depends(staff), c=Depends(conn)):
    try:
        if dob:
            ledger.age(dob)
        c.execute("INSERT INTO principal(ref,name,phone,dob,language) VALUES (?,?,?,?,?)",
                  (ref.strip(), name.strip(), phone.strip() or None, dob or None, language.strip().lower() or "en"))
    except Exception as e:
        return back("/patients", err=f"Could not add patient: {e}")
    db.audit(c, user, "principal.add", ref)
    return back(f"/patients/{quote(ref.strip())}", msg="Patient added")


def _patient(c, ref):
    p = c.execute("SELECT * FROM principal WHERE ref=?", (ref,)).fetchone()
    if not p:
        raise HTTPException(404, "No such patient")
    return p


@router.get("/patients/{ref}", response_class=HTMLResponse)
def patient(ref: str, request: Request, user=Depends(staff), c=Depends(conn)):
    p = _patient(c, ref)
    purposes = []
    for pu in c.execute("SELECT * FROM purpose ORDER BY code"):
        purposes.append({"p": pu, "ev": ledger.status(c, p["id"], pu["id"]),
                         "check": ledger.check(c, ref, pu["code"])})
    history = c.execute("""SELECT e.*, pu.code AS purpose, n.language, substr(n.content_hash,1,10) AS nh
                           FROM consent_event e JOIN purpose pu ON pu.id=e.purpose_id
                           LEFT JOIN notice_version n ON n.id=e.notice_id WHERE e.principal_id=? ORDER BY e.seq DESC""",
                        (p["id"],)).fetchall()
    reps = c.execute("SELECT * FROM representative WHERE principal_id=?", (p["id"],)).fetchall()
    return page(request, "patient.html", user, p=p, purposes=purposes, history=history, reps=reps,
                minor=ledger.is_minor(p), channels=sorted(ledger.CHANNELS), age=ledger.age(p["dob"]),
                msg=request.query_params.get("msg"), err=request.query_params.get("err"))


@router.post("/patients/{ref}/guardian", dependencies=[Depends(same_origin)])
def guardian(ref: str, name: str = Form(...), relation: str = Form(...), proof: str = Form(...),
             user=Depends(staff), c=Depends(conn)):
    p = _patient(c, ref)
    if not proof.strip():
        return back(f"/patients/{quote(ref)}", err="Record the proof of identity and relationship that was checked")
    c.execute("INSERT INTO representative(principal_id,name,relation,proof) VALUES (?,?,?,?)",
              (p["id"], name.strip(), relation.strip(), proof.strip()))
    db.audit(c, user, "representative.add", ref)
    return back(f"/patients/{quote(ref)}", msg="Guardian recorded")


@router.post("/patients/{ref}/consent", dependencies=[Depends(same_origin)])
def consent(ref: str, purpose_id: int = Form(...), action: str = Form(...), channel: str = Form("front_desk"),
            representative_id: str = Form(""), user=Depends(staff), c=Depends(conn)):
    p = _patient(c, ref)
    try:
        ev, created = ledger.record(c, p["id"], purpose_id, action, channel, user,
                                    int(representative_id) if representative_id else None)
    except ledger.LedgerError as e:
        return back(f"/patients/{quote(ref)}", err=str(e))
    if created:
        db.audit(c, user, f"consent.{action}", f"{ref} purpose={purpose_id} seq={ev['seq']}")
    return back(f"/patients/{quote(ref)}", msg=f"Recorded as event #{ev['seq']}" if created else "Already in that state")


# ---- propagation and audit -----------------------------------------------------------------

@router.get("/propagation", response_class=HTMLResponse)
def propagation(request: Request, user=Depends(staff), c=Depends(conn)):
    rows = c.execute("""SELECT pr.*, s.name AS system, s.webhook_url, e.seq, e.action, pu.code AS purpose, p.ref AS patient,
                        (pr.status='delivered' AND pr.delivered_at < strftime('%Y-%m-%dT%H:%M:%SZ','now', ?)) AS overdue
                        FROM propagation pr JOIN system s ON s.id=pr.system_id JOIN consent_event e ON e.id=pr.event_id
                        JOIN purpose pu ON pu.id=e.purpose_id JOIN principal p ON p.id=e.principal_id
                        ORDER BY pr.id DESC LIMIT 200""", (f"-{config.ACK_OVERDUE_SECONDS} seconds",)).fetchall()
    return page(request, "propagation.html", user, rows=rows, msg=request.query_params.get("msg"))


@router.post("/propagation/run", dependencies=[Depends(same_origin)])
def run_now(user=Depends(staff), c=Depends(conn)):
    s = worker.deliver_due(c)
    return back("/propagation", msg=f"Delivered {s['delivered']}, will retry {s['retry']}, gave up {s['failed']}")


@router.get("/audit", response_class=HTMLResponse)
def audit(request: Request, user=Depends(staff), c=Depends(conn)):
    return page(request, "audit.html", user, rows=c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 300").fetchall(),
                chain=ledger.verify_chain(c))


# ---- assessment ----------------------------------------------------------------------------

@router.get("/assessment", response_class=HTMLResponse)
def assessment_form(request: Request, user=Depends(staff), c=Depends(conn)):
    past = c.execute("SELECT id, hospital, score, created_at FROM assessment ORDER BY id DESC LIMIT 20").fetchall()
    return page(request, "assessment.html", user, questions=asm.QUESTIONS, past=past)


@router.post("/assessment", dependencies=[Depends(same_origin)])
async def assessment_submit(request: Request, user=Depends(staff), c=Depends(conn)):
    f = await request.form()
    answers = {q[0]: f.get(q[0], "no") for q in asm.QUESTIONS}
    r = asm.score(answers)
    cur = c.execute("INSERT INTO assessment(hospital,answers,score) VALUES (?,?,?)",
                    ((f.get("hospital") or "Unnamed hospital")[:120], json.dumps(answers), r["score"]))
    return RedirectResponse(f"/assessment/{cur.lastrowid}", status_code=303)


@router.get("/assessment/{aid}", response_class=HTMLResponse)
def assessment_report(aid: int, request: Request, user=Depends(staff), c=Depends(conn)):
    a = c.execute("SELECT * FROM assessment WHERE id=?", (aid,)).fetchone()
    if not a:
        raise HTTPException(404, "No such assessment")
    return page(request, "assessment_report.html", user, a=a, r=asm.score(json.loads(a["answers"])))


# ---- API keys ------------------------------------------------------------------------------

@router.get("/keys", response_class=HTMLResponse)
def keys(request: Request, user=Depends(staff), c=Depends(conn)):
    return page(request, "keys.html", user, rows=c.execute("SELECT * FROM api_key ORDER BY id DESC").fetchall(),
                scopes=apikeys.SCOPES, bootstrap=bool(config.bootstrap_api_key()), new=None,
                msg=request.query_params.get("msg"), err=request.query_params.get("err"))


@router.post("/keys", dependencies=[Depends(same_origin)], response_class=HTMLResponse)
def create_key(request: Request, name: str = Form(...), scope: str = Form("check"), user=Depends(staff), c=Depends(conn)):
    try:
        token = apikeys.create(c, name, scope)
    except ValueError as e:
        return back("/keys", err=str(e))
    db.audit(c, user, "apikey.create", f"{name.strip()[:80]} scope={scope}")
    # Rendered directly (not redirected) so the token is shown exactly once and never lands in a URL or history.
    return page(request, "keys.html", user, rows=c.execute("SELECT * FROM api_key ORDER BY id DESC").fetchall(),
                scopes=apikeys.SCOPES, bootstrap=bool(config.bootstrap_api_key()), new={"name": name, "token": token},
                msg=None, err=None)


@router.post("/keys/{kid}/revoke", dependencies=[Depends(same_origin)])
def revoke_key(kid: int, user=Depends(staff), c=Depends(conn)):
    ok = apikeys.revoke(c, kid)
    db.audit(c, user, "apikey.revoke", str(kid))
    return back("/keys", msg="Key revoked" if ok else "No such live key")
