"""Named, scoped, revocable API keys. Only a SHA-256 of each key is stored (keys are 256-bit random,
so a plain hash is sufficient); the token is shown once at creation.

Scopes, each including the ones before it:  check < consent < admin
  check    GET /check and read endpoints
  consent  also record grants and withdrawals, add patients, run delivery
  admin    everything (also manages keys in the console)
"""
import hashlib
import hmac
import secrets

from . import config
from .ledger import now

SCOPES = ("check", "consent", "admin")


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create(c, name: str, scope: str) -> str:
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {SCOPES}")
    if not name.strip():
        raise ValueError("name is required")
    token = "hdp_" + secrets.token_urlsafe(32)
    c.execute("INSERT INTO api_key(name, scope, key_hash, prefix, created_at) VALUES (?,?,?,?,?)",
              (name.strip()[:80], scope, _h(token), token[:10], now()))
    return token


def revoke(c, key_id: int) -> bool:
    return c.execute("UPDATE api_key SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (now(), key_id)).rowcount > 0


def verify(c, token: str) -> dict | None:
    """Return {'name', 'scope'} for a live key, else None. Touches last_used_at."""
    if not token:
        return None
    boot = config.bootstrap_api_key()
    if boot and hmac.compare_digest(token, boot):
        return {"name": "bootstrap (HDP_API_KEY)", "scope": "admin"}
    r = c.execute("SELECT id, name, scope FROM api_key WHERE key_hash=? AND revoked_at IS NULL", (_h(token),)).fetchone()
    if not r:
        return None
    c.execute("UPDATE api_key SET last_used_at=? WHERE id=?", (now(), r["id"]))
    return {"name": r["name"], "scope": r["scope"], "id": r["id"]}


def allows(have: str, need: str) -> bool:
    return SCOPES.index(have) >= SCOPES.index(need)


def main(argv=None) -> None:
    """CLI:  python -m hospitalconsent.apikeys create NAME --scope consent | list | revoke ID"""
    import argparse
    from . import db
    ap = argparse.ArgumentParser(prog="hospitalconsent.apikeys")
    sub = ap.add_subparsers(dest="cmd", required=True)
    cr = sub.add_parser("create"); cr.add_argument("name"); cr.add_argument("--scope", choices=SCOPES, default="check")
    sub.add_parser("list")
    rv = sub.add_parser("revoke"); rv.add_argument("id", type=int)
    a = ap.parse_args(argv)
    c = db.connect()
    if a.cmd == "create":
        t = create(c, a.name, a.scope)
        db.audit(c, "cli", "apikey.create", f"{a.name} scope={a.scope}")
        print(f"Created '{a.name}' ({a.scope}). Copy it now; it cannot be shown again:\n{t}")
    elif a.cmd == "list":
        for r in c.execute("SELECT * FROM api_key ORDER BY id"):
            print(r["id"], r["prefix"] + "…", r["scope"], r["name"], "REVOKED" if r["revoked_at"] else f"last used {r['last_used_at'] or 'never'}")
    else:
        ok = revoke(c, a.id)
        db.audit(c, "cli", "apikey.revoke", str(a.id))
        print("Revoked." if ok else "No such live key.")


if __name__ == "__main__":
    main()
