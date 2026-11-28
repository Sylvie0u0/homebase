"""Web Push: notifications on the phone's lock screen, even when the app is closed.

How it works:
  * Homebase has one VAPID key pair (made on first use, kept in the local database).
  * The browser subscribes with the public key and gives us an endpoint URL (Apple / Google / Mozilla's
    push service) plus its own encryption keys. We store that subscription.
  * To notify, we encrypt a small JSON payload for each subscription and POST it to its endpoint
    (`pywebpush` does the encryption and the signed VAPID header).

Browsers only allow push on HTTPS pages; on iPhone the page must also be added to the Home Screen.
"""
from __future__ import annotations

import asyncio
import base64
import json

from . import config, db

STATE = {"last": ""}


def available() -> bool:
    try:
        import pywebpush  # noqa: F401
        return True
    except ImportError:
        return False


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def keys() -> tuple[str, str]:
    """(private key for signing, public key for the browser) — both base64url."""
    priv, pub = db.get_kv("vapid_private"), db.get_kv("vapid_public")
    if priv and pub:
        return priv, pub
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    priv = _b64(key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    pub = _b64(key.public_key().public_bytes(serialization.Encoding.X962,
                                             serialization.PublicFormat.UncompressedPoint))
    db.set_kv("vapid_private", priv)
    db.set_kv("vapid_public", pub)
    return priv, pub


def public_key() -> str:
    return keys()[1]


def subscribe(sub: dict) -> None:
    endpoint = sub.get("endpoint", "")
    k = sub.get("keys") or {}
    if not endpoint.startswith("https://") or not k.get("p256dh") or not k.get("auth"):
        raise ValueError("bad subscription")
    db.execute("INSERT OR REPLACE INTO push_subs(endpoint, sub, created_at) VALUES(?,?,?)",
               (endpoint, json.dumps({"endpoint": endpoint, "keys": {"p256dh": k["p256dh"], "auth": k["auth"]}}),
                db.now_iso()))


def unsubscribe(endpoint: str) -> None:
    db.execute("DELETE FROM push_subs WHERE endpoint = ?", (endpoint,))


def count() -> int:
    return db.one("SELECT COUNT(*) AS n FROM push_subs")["n"]


def _send_one(sub: dict, payload: str) -> int:
    """POST one encrypted message. Returns the HTTP status (201 = accepted)."""
    from pywebpush import WebPushException, webpush
    try:
        r = webpush(subscription_info=sub, data=payload, vapid_private_key=keys()[0],
                    vapid_claims={"sub": config.VAPID_SUBJECT}, ttl=6 * 3600, timeout=15)
        return getattr(r, "status_code", 201)
    except WebPushException as e:
        return getattr(e.response, "status_code", 0) or 0


async def send(title: str, body: str, tag: str | None = None, url: str = "/") -> int:
    """Notify every subscribed device. Returns how many accepted it. Never raises."""
    rows = db.query("SELECT endpoint, sub FROM push_subs")
    if not rows or not available():
        return 0
    payload = json.dumps({"title": title, "body": body[:240], "tag": tag, "url": url}, ensure_ascii=False)
    ok = 0
    for r in rows:
        try:
            status = await asyncio.to_thread(_send_one, json.loads(r["sub"]), payload)
        except Exception as e:  # noqa: BLE001
            STATE["last"] = f"error: {e}"
            continue
        if status in (404, 410):                 # the device unsubscribed / the app was removed
            unsubscribe(r["endpoint"])
        elif 200 <= status < 300:
            ok += 1
        STATE["last"] = f"HTTP {status}"
    return ok
