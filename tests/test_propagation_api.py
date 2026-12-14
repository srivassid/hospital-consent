import json

import httpx

from hospitalconsent import ledger, worker, assessment

H = {"Authorization": "Bearer test-key"}


def setup_consent(c):
    a = c.execute("SELECT id FROM principal WHERE ref='A1'").fetchone()["id"]
    m = c.execute("SELECT id FROM purpose WHERE code='mkt'").fetchone()["id"]
    return a, m


def test_withdrawal_queues_one_row_per_linked_system(world):
    a, m = setup_consent(world)
    ledger.record(world, a, m, "granted", "web", "x")
    ledger.record(world, a, m, "withdrawn", "web", "x")
    rows = world.execute("SELECT * FROM propagation").fetchall()
    assert len(rows) == 2 and {r["system_id"] for r in rows} == {1}
    # a purpose with no linked systems queues nothing
    r2 = world.execute("SELECT id FROM purpose WHERE code='remind'").fetchone()["id"]
    ledger.record(world, a, r2, "granted", "web", "x")
    assert world.execute("SELECT COUNT(*) FROM propagation").fetchone()[0] == 2


def test_webhook_is_signed_and_marks_delivered(world):
    a, m = setup_consent(world)
    ledger.record(world, a, m, "granted", "web", "x")
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(200, json={"ok": True})
    stats = worker.deliver_due(world, httpx.Client(transport=httpx.MockTransport(handler)))
    assert stats["delivered"] == 1
    req = seen[0]
    assert req.headers["x-hdp-signature"] == worker.sign("s3cret", req.content)
    body = json.loads(req.content)
    assert body["principal"] == "A1" and body["purpose"] == "mkt" and body["action"] == "granted"
    assert world.execute("SELECT status FROM propagation").fetchone()["status"] == "delivered"


def test_failed_delivery_retries_then_gives_up(world, monkeypatch):
    a, m = setup_consent(world)
    ledger.record(world, a, m, "granted", "web", "x")
    down = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    assert worker.deliver_due(world, down)["retry"] == 1
    r = world.execute("SELECT * FROM propagation").fetchone()
    assert r["status"] == "pending" and r["attempts"] == 1 and r["next_attempt"] > ledger.now()
    # not due yet: nothing is tried
    assert worker.deliver_due(world, down) == {"delivered": 0, "retry": 0, "failed": 0}
    monkeypatch.setattr("hospitalconsent.config.MAX_ATTEMPTS", 2)
    world.execute("UPDATE propagation SET next_attempt='2000-01-01T00:00:00Z'")
    assert worker.deliver_due(world, down)["failed"] == 1
    assert world.execute("SELECT status FROM propagation").fetchone()["status"] == "failed"


def test_outage_does_not_lose_the_withdrawal(world):
    a, m = setup_consent(world)
    ledger.record(world, a, m, "granted", "web", "x")
    ledger.record(world, a, m, "withdrawn", "web", "x")
    down = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    worker.deliver_due(world, down)
    world.execute("UPDATE propagation SET next_attempt='2000-01-01T00:00:00Z'")
    got = []
    up = httpx.Client(transport=httpx.MockTransport(lambda r: (got.append(json.loads(r.content)), httpx.Response(200))[1]))
    worker.deliver_due(world, up)
    assert [g["action"] for g in got] == ["granted", "withdrawn"]  # delivered in order


def test_api_requires_key(client):
    assert client.get("/api/v1/check?principal=a&purpose=b").status_code == 401
    assert client.get("/api/v1/check?principal=a&purpose=b", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_api_end_to_end_with_ack(client, world):
    r = client.post("/api/v1/consents", headers=H, json={"principal": "A1", "purpose": "mkt", "action": "granted", "channel": "front_desk", "actor": "desk"})
    assert r.status_code == 200 and r.json()["created"]
    assert client.get("/api/v1/check", params={"principal": "A1", "purpose": "mkt"}, headers=H).json()["allowed"] is True
    client.post("/api/v1/consents", headers=H, json={"principal": "A1", "purpose": "mkt", "action": "withdrawn", "channel": "web"})
    assert client.get("/api/v1/check", params={"principal": "A1", "purpose": "mkt"}, headers=H).json()["allowed"] is False
    # the CRM pulls its pending items with its own secret and acknowledges
    assert client.get("/api/v1/outbox", headers=H).status_code == 401  # hospital key is not a system secret
    items = client.get("/api/v1/outbox", headers={"Authorization": "Bearer s3cret"}).json()
    assert [i["action"] for i in items] == ["granted", "withdrawn"]
    for i in items:
        assert client.post(f"/api/v1/propagation/{i['propagation_id']}/ack", headers={"Authorization": "Bearer s3cret"}).json()["status"] == "acked"
    assert client.get("/api/v1/ledger/verify", headers=H).json()["ok"]


def test_api_rejects_bad_consent(client, world):
    r = client.post("/api/v1/consents", headers=H, json={"principal": "K1", "purpose": "mkt", "action": "granted", "channel": "web"})
    assert r.status_code == 422
    assert client.post("/api/v1/consents", headers=H, json={"principal": "ZZ", "purpose": "mkt", "action": "granted"}).status_code == 404


def test_system_cannot_ack_another_systems_item(client, world):
    world.execute("INSERT INTO system(name,secret) VALUES ('Other','other-secret')")
    client.post("/api/v1/consents", headers=H, json={"principal": "A1", "purpose": "mkt", "action": "granted", "channel": "web"})
    pid = world.execute("SELECT id FROM propagation").fetchone()["id"]
    assert client.post(f"/api/v1/propagation/{pid}/ack", headers={"Authorization": "Bearer other-secret"}).status_code == 404


def test_console_needs_login_and_same_origin(client, world):
    assert client.get("/").status_code == 401
    assert client.get("/", auth=("staff", "wrong")).status_code == 401
    ok = client.get("/", auth=("staff", "pw"))
    assert ok.status_code == 200 and "intact" in ok.text
    r = client.post("/patients/A1/consent", auth=("staff", "pw"), headers={"origin": "http://evil.example"},
                    data={"purpose_id": 1, "action": "granted"})
    assert r.status_code == 403


def test_console_pages_render_and_consent_flow(client, world):
    auth = ("staff", "pw")
    for path in ("/", "/register", "/patients", "/patients/A1", "/propagation", "/audit", "/assessment", "/register/ropa.csv"):
        assert client.get(path, auth=auth).status_code == 200, path
    r = client.post("/patients/A1/consent", auth=auth, follow_redirects=False,
                    data={"purpose_id": 1, "action": "granted", "channel": "front_desk"})
    assert r.status_code == 303
    assert "allowed" in client.get("/patients/A1", auth=auth).text
    assert "A1" in client.get("/audit", auth=auth).text


def test_ropa_csv_neutralises_formulas(client, world):
    world.execute("UPDATE purpose SET name='=HYPERLINK(\"http://x\")' WHERE code='mkt'")
    csv = client.get("/register/ropa.csv", auth=("staff", "pw")).text
    assert "'=HYPERLINK" in csv and ',=HYPERLINK' not in csv


def test_assessment_scoring_and_report(client):
    full = {q[0]: "yes" for q in assessment.QUESTIONS}
    assert assessment.score(full)["score"] == 100 and assessment.score(full)["gaps"] == []
    none = assessment.score({})
    assert none["score"] == 0 and len(none["gaps"]) == len(assessment.QUESTIONS)
    assert none["gaps"][0]["severity"] == 3  # most serious first
    half = assessment.score({q[0]: "partial" for q in assessment.QUESTIONS})
    assert half["score"] == 50.0
    form = {"hospital": "Test <b>Hospital</b>", **{q[0]: "no" for q in assessment.QUESTIONS}}
    r = client.post("/assessment", auth=("staff", "pw"), data=form, follow_redirects=True)
    assert r.status_code == 200 and "Test &lt;b&gt;Hospital" in r.text
