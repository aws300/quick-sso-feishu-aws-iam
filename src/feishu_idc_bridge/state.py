"""Tamper-proof, short-lived state carried through the Feishu OAuth round trip.

The state holds the SAML AuthnRequest ID / RelayState (SP-initiated) and the PKCE verifier.
It is HMAC-SHA256 signed so the Lambda stays stateless (no DynamoDB needed).
"""
import base64
import hashlib
import hmac
import json
import os
import time


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def new_nonce() -> str:
    return _b64(os.urandom(18))


def pack(payload: dict, key: bytes, ttl_seconds: int = 600) -> str:
    body = dict(payload, exp=int(time.time()) + ttl_seconds)
    raw = _b64(json.dumps(body, separators=(",", ":")).encode())
    sig = _b64(hmac.new(key, raw.encode(), hashlib.sha256).digest())
    return f"{raw}.{sig}"


def unpack(token: str, key: bytes) -> dict:
    try:
        raw, sig = token.split(".", 1)
    except ValueError as exc:
        raise ValueError("malformed state") from exc
    expected = _b64(hmac.new(key, raw.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        raise ValueError("bad state signature")
    body = json.loads(_unb64(raw))
    if body.get("exp", 0) < time.time():
        raise ValueError("state expired")
    return body


def pkce_pair() -> tuple[str, str]:
    verifier = _b64(os.urandom(48))
    challenge = _b64(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge
