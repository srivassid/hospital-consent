"""Settings. Everything comes from environment variables; a .env file in the working directory or the
project root is loaded first (real environment variables win). See .env.example."""
import json
import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    for p in {Path.cwd() / ".env", ROOT / ".env"}:
        if not p.is_file():
            continue
        for line in p.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("'\""))


_load_dotenv()


def get(name: str, default: str | None = None) -> str | None:
    """Read a setting. Plugins use this for their own credentials, e.g. get('HDP_PLUGIN_TWILIO_TOKEN')."""
    return os.environ.get(name, default)


def db_path() -> str:
    return get("HDP_DB") or str(ROOT / "data" / "hdp.sqlite")


def admin_password() -> str:
    """Console password. If unset, one is generated once into data/keys.json (gitignored) for local use."""
    if get("HDP_ADMIN_PASSWORD"):
        return get("HDP_ADMIN_PASSWORD")
    p = ROOT / "data" / "keys.json"
    if p.exists():
        return json.loads(p.read_text())["admin_password"]
    p.parent.mkdir(exist_ok=True)
    pw = secrets.token_urlsafe(12)
    p.write_text(json.dumps({"admin_password": pw}))
    p.chmod(0o600)
    return pw


def bootstrap_api_key() -> str | None:
    """Optional HDP_API_KEY: an admin-scope key that works without a database row. Prefer named keys."""
    return get("HDP_API_KEY")


def plugin_modules() -> list[str]:
    return [m.strip() for m in (get("HDP_PLUGINS") or "").split(",") if m.strip()]


MAX_ATTEMPTS = 6            # delivery attempts before a propagation is marked failed
ACK_OVERDUE_SECONDS = 3600  # delivered but not acknowledged after this long shows as overdue
