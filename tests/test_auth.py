import base64
import os

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from polybtc.auth import Keys, KeysError, env_file_open_to_others, load_keys, read_env_file


def new_keys():
    seed = os.urandom(32)
    private = ed25519.Ed25519PrivateKey.from_private_bytes(seed)
    public = private.public_key()
    # Polymarket's secrets may be the 64-byte seed + public key; only the first 32 bytes count
    secret = base64.b64encode(seed + public.public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
    return Keys("6f1c6b9e-0000-4000-8000-000000000001", secret), public


def test_headers_carry_a_signature_of_time_method_and_path():
    keys, public = new_keys()
    h = keys.headers("get", "/v1/account/balances", now_ms=1794978000123)
    assert h["X-PM-Access-Key"] == keys.key_id and h["X-PM-Timestamp"] == "1794978000123"
    public.verify(base64.b64decode(h["X-PM-Signature"]), b"1794978000123GET/v1/account/balances")


def test_the_secret_never_shows():
    keys, _ = new_keys()
    assert keys.secret not in repr(keys) and keys.secret not in str(keys)


def test_a_bad_secret_is_reported():
    with pytest.raises(KeysError):
        Keys("id", "not base64!").headers("GET", "/x")
    with pytest.raises(KeysError):
        Keys("id", base64.b64encode(b"short").decode()).headers("GET", "/x")


def test_keys_from_the_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("POLYMARKET_US_KEY_ID", raising=False)
    monkeypatch.delenv("POLYMARKET_US_SECRET_KEY", raising=False)
    assert load_keys(tmp_path) is None
    (tmp_path / ".env").write_text("# mine\nPOLYMARKET_US_KEY_ID=your-api-key-id\n"
                                   "POLYMARKET_US_SECRET_KEY=your-base64-ed25519-secret\n")
    assert load_keys(tmp_path) is None  # still the placeholders from .env.example
    (tmp_path / ".env").write_text('POLYMARKET_US_KEY_ID="abc"\n'
                                   "export POLYMARKET_US_SECRET_KEY=c2Vj\n")
    keys = load_keys(tmp_path)
    assert keys.key_id == "abc" and keys.secret == "c2Vj"
    assert read_env_file(tmp_path / "missing") == {}


def test_env_file_permissions(tmp_path):
    path = tmp_path / ".env"
    path.write_text("x=1\n")
    path.chmod(0o644)
    assert env_file_open_to_others(tmp_path)
    path.chmod(0o600)
    assert not env_file_open_to_others(tmp_path)
