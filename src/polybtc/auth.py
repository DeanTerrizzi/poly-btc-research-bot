"""Polymarket US API keys: reading them from .env, and signing requests with them.

The keys live in the project's .env file, which git ignores:

    POLYMARKET_US_KEY_ID=...        the key's ID (a UUID)
    POLYMARKET_US_SECRET_KEY=...    its secret, base64 (the first 32 bytes are an Ed25519 seed)

Every authenticated request carries three headers (docs.polymarket.us/api-reference/
authentication): the key ID, the time in milliseconds (within 30 s of Polymarket's clock),
and an Ed25519 signature of the time, the HTTP method and the path, joined with nothing
between them, base64-encoded. A WebSocket handshake signs "GET" and its path the same way.

Nothing here prints or logs the secret, and `Keys` doesn't show it in its repr.
"""

from __future__ import annotations

import base64
import os
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ed25519

KEY_ID = "POLYMARKET_US_KEY_ID"
SECRET = "POLYMARKET_US_SECRET_KEY"


class KeysError(Exception):
    """The keys are missing or can't be used."""


@dataclass(frozen=True)
class Keys:
    key_id: str
    secret: str = field(repr=False)

    def _private_key(self) -> ed25519.Ed25519PrivateKey:
        try:
            raw = base64.b64decode(self.secret, validate=True)
        except (ValueError, TypeError) as e:
            raise KeysError("the secret key isn't valid base64") from e
        if len(raw) < 32:
            raise KeysError("the secret key is too short to be an Ed25519 key")
        return ed25519.Ed25519PrivateKey.from_private_bytes(raw[:32])

    def headers(self, method: str, path: str, now_ms: int | None = None) -> dict[str, str]:
        """The three authentication headers for `method` and `path` (no query string)."""
        timestamp = str(int(time.time() * 1000) if now_ms is None else now_ms)
        message = f"{timestamp}{method.upper()}{path}".encode()
        signature = base64.b64encode(self._private_key().sign(message)).decode()
        return {"X-PM-Access-Key": self.key_id, "X-PM-Timestamp": timestamp,
                "X-PM-Signature": signature}


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=value lines from a .env file (blank lines and # comments ignored, quotes removed)."""
    values = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip().removeprefix("export ").strip()
        value = value.strip().strip('"').strip("'")
        values[name] = value
    return values


def load_keys(project: Path) -> Keys | None:
    """The keys from the environment or the project's .env file, or None if they aren't set
    (or still hold .env.example's placeholders)."""
    values = {**read_env_file(project / ".env"), **{k: v for k, v in os.environ.items()
                                                     if k in (KEY_ID, SECRET)}}
    key_id, secret = values.get(KEY_ID, ""), values.get(SECRET, "")
    if not key_id or not secret or key_id.startswith("your-") or secret.startswith("your-"):
        return None
    return Keys(key_id, secret)


def env_file_open_to_others(project: Path) -> bool:
    """True if users other than the owner can read .env (chmod 600 fixes it)."""
    path = project / ".env"
    if not path.exists():
        return False
    return bool(path.stat().st_mode & (stat.S_IRGRP | stat.S_IROTH))
