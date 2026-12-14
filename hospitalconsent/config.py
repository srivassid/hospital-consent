"""Settings. Secrets come from the environment, else are generated once into data/keys.json (gitignored)."""
import json
import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def db_path() -> str:
    return os.environ.get("HDP_DB", str(ROOT / "data" / "hdp.sqlite"))


def _keys() -> dict:
    p = ROOT / "data" / "keys.json"
    if p.exists():
        return json.loads(p.read_text())
    p.parent.mkdir(exist_ok=True)
    k = {"api_key": secrets.token_urlsafe(32), "admin_password": secrets.token_urlsafe(12)}
    p.write_text(json.dumps(k))
    p.chmod(0o600)
    return k


def api_key() -> str:
    return os.environ.get("HDP_API_KEY") or _keys()["api_key"]


def admin_password() -> str:
    return os.environ.get("HDP_ADMIN_PASSWORD") or _keys()["admin_password"]


MAX_ATTEMPTS = 6          # webhook delivery attempts before a propagation is marked failed
ACK_OVERDUE_SECONDS = 3600  # delivered but not acknowledged after this long shows as overdue
