"""Delivery transports: how a consent change reaches a downstream system.

A transport is a function  send(system, event, body, client)  that returns normally on success and raises on
failure (the worker then retries with backoff). `system` is the system row (name, webhook_url, secret, kind),
`event` the payload dict, `body` its JSON bytes, `client` a shared httpx.Client.

Built in: 'webhook' (signed HTTP POST) and 'pull' (the system fetches /api/v1/outbox itself).
Add your own from a plugin module listed in HDP_PLUGINS; see docs/PLUGINS.md.
"""
import hashlib
import hmac
import importlib
from typing import Callable

import httpx

from . import config

Transport = Callable[[dict, dict, bytes, httpx.Client], None]
_registry: dict[str, Transport] = {}
PULL = "pull"


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def register_transport(name: str, fn: Transport, *, replace: bool = False) -> None:
    if name == PULL:
        raise ValueError("'pull' is reserved")
    if name in _registry and not replace:
        raise ValueError(f"transport '{name}' is already registered")
    _registry[name] = fn


def get(name: str) -> Transport | None:
    return _registry.get(name)


def names() -> list[str]:
    return [PULL, *sorted(_registry)]


def webhook(system, event, body, client) -> None:
    if not system["webhook_url"]:
        raise ValueError("system has no webhook_url")
    r = client.post(system["webhook_url"], content=body, headers={
        "Content-Type": "application/json", "X-HDP-Signature": sign(system["secret"], body)})
    r.raise_for_status()


register_transport("webhook", webhook)

_loaded: set[str] = set()


def load_plugins() -> list[str]:
    """Import every module in HDP_PLUGINS. Each should call register_transport() at import time.
    A broken plugin is reported and skipped; it must not take the ledger down."""
    ok = []
    for m in config.plugin_modules():
        if m in _loaded:
            ok.append(m)
            continue
        try:
            importlib.import_module(m)
            _loaded.add(m)
            ok.append(m)
        except Exception as e:  # noqa: BLE001
            print(f"[hospitalconsent] plugin {m!r} failed to load: {e}", flush=True)
    return ok
