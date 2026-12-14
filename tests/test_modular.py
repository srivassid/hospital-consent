import sqlite3

import httpx
import pytest

from hospitalconsent import apikeys, db, ledger, transports, worker


def grant(c):
    a = c.execute("SELECT id FROM principal WHERE ref='A1'").fetchone()["id"]
    m = c.execute("SELECT id FROM purpose WHERE code='mkt'").fetchone()["id"]
    ledger.record(c, a, m, "granted", "web", "x")


# ---- API keys ----

def test_key_is_stored_hashed_and_verifies(c):
    t = apikeys.create(c, "billing", "consent")
    assert t.startswith("hdp_")
    stored = c.execute("SELECT * FROM api_key").fetchone()
    assert t not in tuple(stored) and stored["key_hash"] != t
    assert apikeys.verify(c, t)["scope"] == "consent"
    assert apikeys.verify(c, t + "x") is None and apikeys.verify(c, "") is None
    assert c.execute("SELECT last_used_at FROM api_key").fetchone()[0]


def test_revoked_key_stops_working(c):
    t = apikeys.create(c, "old", "check")
    apikeys.revoke(c, 1)
    assert apikeys.verify(c, t) is None
    assert apikeys.revoke(c, 1) is False


def test_bad_scope_or_name_rejected(c):
    with pytest.raises(ValueError):
        apikeys.create(c, "x", "root")
    with pytest.raises(ValueError):
        apikeys.create(c, "  ", "check")


def test_scopes_are_enforced_on_routes(client, world):
    chk = apikeys.create(world, "reader", "check")
    con = apikeys.create(world, "writer", "consent")
    h = lambda t: {"Authorization": f"Bearer {t}"}
    body = {"principal": "A1", "purpose": "mkt", "action": "granted", "channel": "web"}
    assert client.get("/api/v1/check", params={"principal": "A1", "purpose": "mkt"}, headers=h(chk)).status_code == 200
    assert client.post("/api/v1/consents", json=body, headers=h(chk)).status_code == 403
    assert client.post("/api/v1/consents", json=body, headers=h(con)).status_code == 200
    assert client.post("/api/v1/propagation/run", headers=h(chk)).status_code == 403
    assert client.get("/api/v1/check", params={"principal": "A1", "purpose": "mkt"}, headers=h("hdp_nope")).status_code == 401


def test_env_bootstrap_key_still_works_and_can_be_absent(client, world, monkeypatch):
    assert client.get("/api/v1/ledger/verify", headers={"Authorization": "Bearer test-key"}).status_code == 200
    monkeypatch.delenv("HDP_API_KEY")
    assert client.get("/api/v1/ledger/verify", headers={"Authorization": "Bearer test-key"}).status_code == 401


def test_console_shows_new_key_once_and_can_revoke(client, world):
    auth = ("staff", "pw")
    r = client.post("/keys", auth=auth, data={"name": "crm", "scope": "check"})
    token = [w for w in r.text.replace("<", " ").replace(">", " ").split() if w.startswith("hdp_") and len(w) > 20][0]
    assert apikeys.verify(world, token)["name"] == "crm"
    assert token not in client.get("/keys", auth=auth).text  # never shown again
    assert client.post("/keys/1/revoke", auth=auth, follow_redirects=False).status_code == 303
    assert apikeys.verify(world, token) is None
    assert client.post("/keys", auth=auth, headers={"origin": "http://evil.example"}, data={"name": "x"}).status_code == 403


def test_cli_creates_and_lists(env, capsys):
    apikeys.main(["create", "ci", "--scope", "admin"])
    out = capsys.readouterr().out
    assert "hdp_" in out
    apikeys.main(["list"])
    assert "ci" in capsys.readouterr().out


# ---- transports and plugins ----

def test_plugin_transport_is_used(world):
    sent = []
    transports.register_transport("capture", lambda s, e, b, cl: sent.append((s["name"], e["action"])), replace=True)
    world.execute("UPDATE system SET transport='capture'")
    grant(world)
    stats = worker.deliver_due(world, httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    assert stats["delivered"] == 1 and sent == [("CRM", "granted")]


def test_plugin_failure_retries_and_records_why(world):
    def boom(*a):
        raise RuntimeError("sms provider down")
    transports.register_transport("boom", boom, replace=True)
    world.execute("UPDATE system SET transport='boom'")
    grant(world)
    assert worker.deliver_due(world)["retry"] == 1
    assert "sms provider down" in world.execute("SELECT last_error FROM propagation").fetchone()[0]


def test_unloaded_transport_is_a_visible_failure_not_a_crash(world):
    world.execute("UPDATE system SET transport='missing_plugin'")
    grant(world)
    assert worker.deliver_due(world)["retry"] == 1
    assert "HDP_PLUGINS" in world.execute("SELECT last_error FROM propagation").fetchone()[0]


def test_pull_systems_are_left_alone(world):
    world.execute("UPDATE system SET transport='pull'")
    grant(world)
    assert worker.deliver_due(world) == {"delivered": 0, "retry": 0, "failed": 0}
    assert world.execute("SELECT status FROM propagation").fetchone()[0] == "pending"


def test_register_rules():
    with pytest.raises(ValueError):
        transports.register_transport("pull", lambda *a: None)
    with pytest.raises(ValueError):
        transports.register_transport("webhook", lambda *a: None)
    assert "pull" in transports.names() and "webhook" in transports.names()


def test_load_plugins_from_env_and_survive_a_broken_one(monkeypatch, capsys):
    monkeypatch.setenv("HDP_PLUGINS", "examples.log_transport, no_such_module")
    assert transports.load_plugins() == ["examples.log_transport"]
    assert "no_such_module" in capsys.readouterr().out
    assert "logfile" in transports.names()


def test_example_plugin_writes_a_line(world, tmp_path, monkeypatch):
    monkeypatch.setenv("HDP_PLUGINS", "examples.log_transport")
    monkeypatch.setenv("HDP_PLUGIN_LOGFILE_PATH", str(tmp_path / "out.log"))
    transports.load_plugins()
    world.execute("UPDATE system SET transport='logfile'")
    grant(world)
    assert worker.deliver_due(world)["delivered"] == 1
    assert '"purpose": "mkt"' in (tmp_path / "out.log").read_text()


def test_console_lists_transports_and_rejects_unknown(client, world):
    auth = ("staff", "pw")
    assert "logfile" in client.get("/register", auth=auth).text or "pull" in client.get("/register", auth=auth).text
    r = client.post("/register/system", auth=auth, follow_redirects=False, data={"name": "X", "transport": "nope"})
    assert "Unknown" in r.headers["location"] or "Unknown" in __import__("urllib.parse").parse.unquote(r.headers["location"])
    r = client.post("/register/system", auth=auth, follow_redirects=False, data={"name": "Y", "transport": "webhook", "webhook_url": "ftp://x"})
    assert world.execute("SELECT COUNT(*) FROM system WHERE name='Y'").fetchone()[0] == 0


# ---- upgrading an existing v0.1 database ----

def test_old_database_is_migrated(tmp_path, monkeypatch):
    path = str(tmp_path / "old.sqlite")
    o = sqlite3.connect(path)
    o.executescript("""CREATE TABLE system (id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, kind TEXT NOT NULL DEFAULT 'internal',
                       webhook_url TEXT, secret TEXT NOT NULL);
                       INSERT INTO system(name,webhook_url,secret) VALUES ('HIS',NULL,'a'),('CRM','http://x/h','b');""")
    o.close()
    monkeypatch.setenv("HDP_DB", path)
    c = db.connect()
    got = {r["name"]: r["transport"] for r in c.execute("SELECT name, transport FROM system")}
    assert got == {"HIS": "pull", "CRM": "webhook"}
    assert c.execute("SELECT COUNT(*) FROM api_key").fetchone()[0] == 0
