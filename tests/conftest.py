import pytest
from fastapi.testclient import TestClient

from hospitalconsent import config, db


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HDP_DB", str(tmp_path / "t.sqlite"))
    monkeypatch.setenv("HDP_API_KEY", "test-key")
    monkeypatch.setenv("HDP_ADMIN_PASSWORD", "pw")
    return tmp_path


@pytest.fixture()
def c(env):
    conn = db.connect()
    yield conn
    conn.close()


@pytest.fixture()
def world(c):
    """Two purposes (one consent+marketing, one care), one system on marketing, an adult and a child."""
    from hospitalconsent import ledger
    c.execute("INSERT INTO purpose(code,name,basis,is_marketing) VALUES ('mkt','Marketing','consent',1)")
    c.execute("INSERT INTO purpose(code,name,basis,care_related) VALUES ('remind','Reminders','consent',0)")
    c.execute("INSERT INTO purpose(code,name,basis,care_related) VALUES ('scan','Imaging share','consent',1)")
    c.execute("INSERT INTO purpose(code,name,basis) VALUES ('treat','Treatment','legitimate_use_other')")
    for code in ("mkt", "remind", "scan"):
        pid = c.execute("SELECT id FROM purpose WHERE code=?", (code,)).fetchone()["id"]
        ledger.publish_notice(c, pid, "en", f"Notice for {code}")
    c.execute("INSERT INTO system(name,webhook_url,secret) VALUES ('CRM','http://crm.test/hook','s3cret')")
    c.execute("INSERT INTO system_purpose SELECT 1, id FROM purpose WHERE code='mkt'")
    c.execute("INSERT INTO principal(ref,name,dob) VALUES ('A1','Adult','1980-01-01')")
    c.execute("INSERT INTO principal(ref,name,dob) VALUES ('K1','Child','2020-01-01')")
    return c


@pytest.fixture()
def client(env):
    from hospitalconsent.app import app
    return TestClient(app)
