"""SQLite storage. Schema is plain SQL that ports to PostgreSQL (swap triggers for rules/RLS)."""
import sqlite3
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS principal (
  id INTEGER PRIMARY KEY, ref TEXT UNIQUE NOT NULL,          -- ref = hospital UHID / MRN
  name TEXT NOT NULL, phone TEXT, dob TEXT, language TEXT NOT NULL DEFAULT 'en',
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')));
CREATE TABLE IF NOT EXISTS representative (
  id INTEGER PRIMARY KEY, principal_id INTEGER NOT NULL REFERENCES principal(id),
  name TEXT NOT NULL, relation TEXT NOT NULL, proof TEXT NOT NULL,   -- proof = document reference checked at the desk
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')));
CREATE TABLE IF NOT EXISTS purpose (
  id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  basis TEXT NOT NULL CHECK (basis IN ('consent','medical_emergency','legal_obligation','legitimate_use_other')),
  data_categories TEXT NOT NULL DEFAULT '', retention_days INTEGER, retention_rule TEXT NOT NULL DEFAULT '',
  is_marketing INTEGER NOT NULL DEFAULT 0,   -- marketing/tracking is never allowed for children
  care_related INTEGER NOT NULL DEFAULT 0);  -- emergency=true may bypass a missing consent only for these
CREATE TABLE IF NOT EXISTS notice_version (
  id INTEGER PRIMARY KEY, purpose_id INTEGER NOT NULL REFERENCES purpose(id),
  language TEXT NOT NULL, text TEXT NOT NULL, content_hash TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')));
CREATE TABLE IF NOT EXISTS system (
  id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, kind TEXT NOT NULL DEFAULT 'internal',
  transport TEXT NOT NULL DEFAULT 'webhook',   -- 'webhook', 'pull', or a name registered by a plugin
  webhook_url TEXT, secret TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS system_purpose (
  system_id INTEGER NOT NULL REFERENCES system(id), purpose_id INTEGER NOT NULL REFERENCES purpose(id),
  PRIMARY KEY (system_id, purpose_id));
CREATE TABLE IF NOT EXISTS vendor (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, system_id INTEGER REFERENCES system(id),
  agreement_ref TEXT NOT NULL DEFAULT '', agreement_expiry TEXT);
CREATE TABLE IF NOT EXISTS consent_event (
  id INTEGER PRIMARY KEY, seq INTEGER UNIQUE NOT NULL,
  principal_id INTEGER NOT NULL REFERENCES principal(id), purpose_id INTEGER NOT NULL REFERENCES purpose(id),
  notice_id INTEGER REFERENCES notice_version(id), representative_id INTEGER REFERENCES representative(id),
  action TEXT NOT NULL CHECK (action IN ('granted','withdrawn')),
  channel TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL,
  prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_consent_latest ON consent_event(principal_id, purpose_id, seq);
CREATE TABLE IF NOT EXISTS propagation (
  id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES consent_event(id),
  system_id INTEGER NOT NULL REFERENCES system(id),
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','delivered','acked','failed')),
  attempts INTEGER NOT NULL DEFAULT 0, next_attempt TEXT NOT NULL, last_error TEXT,
  delivered_at TEXT, acked_at TEXT);
CREATE INDEX IF NOT EXISTS ix_prop_due ON propagation(status, next_attempt);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS api_key (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, scope TEXT NOT NULL CHECK (scope IN ('check','consent','admin')),
  key_hash TEXT UNIQUE NOT NULL, prefix TEXT NOT NULL, created_at TEXT NOT NULL, last_used_at TEXT, revoked_at TEXT);
CREATE TABLE IF NOT EXISTS assessment (
  id INTEGER PRIMARY KEY, hospital TEXT NOT NULL, answers TEXT NOT NULL, score REAL NOT NULL,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')));

-- Append-only: the ledger and the audit trail cannot be edited or deleted through SQL.
CREATE TRIGGER IF NOT EXISTS consent_event_no_update BEFORE UPDATE ON consent_event
  BEGIN SELECT RAISE(ABORT, 'consent_event is append-only'); END;
CREATE TRIGGER IF NOT EXISTS consent_event_no_delete BEFORE DELETE ON consent_event
  BEGIN SELECT RAISE(ABORT, 'consent_event is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
  BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
  BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS notice_no_update BEFORE UPDATE ON notice_version
  BEGIN SELECT RAISE(ABORT, 'notice_version is immutable; publish a new version'); END;
"""

_ready: set[str] = set()


def connect() -> sqlite3.Connection:
    path = config.db_path()
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, isolation_level=None, timeout=15, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA journal_mode=WAL")
    if path not in _ready:
        c.executescript(SCHEMA)
        if "transport" not in {r[1] for r in c.execute("PRAGMA table_info(system)")}:  # databases from v0.1
            c.execute("ALTER TABLE system ADD COLUMN transport TEXT NOT NULL DEFAULT 'webhook'")
            c.execute("UPDATE system SET transport='pull' WHERE webhook_url IS NULL OR webhook_url=''")
        _ready.add(path)
    return c


def audit(c: sqlite3.Connection, actor: str, action: str, detail: str = "") -> None:
    c.execute("INSERT INTO audit(at, actor, action, detail) VALUES (strftime('%Y-%m-%dT%H:%M:%SZ','now'),?,?,?)",
              (actor, action, detail))
