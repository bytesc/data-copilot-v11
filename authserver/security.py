"""Cryptographic helpers for authserver: key management, password hashing,
JWT signing/verification and JWKS publication.
"""

import hashlib
import hmac
import os
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError, InvalidHashError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from auth_config import config

_ALG = config["jwt"]["algorithm"]
_ISSUER = config["jwt"]["issuer"]
_AUDIENCE = config["jwt"]["audience"]
_ACCESS_TTL = int(config["jwt"]["access_ttl"])
_REFRESH_TTL = int(config["jwt"]["refresh_ttl"])

_ph = PasswordHasher()


# --------------------------------------------------------------------------
# Key material
# --------------------------------------------------------------------------

def _generate_rsa_keypair(private_path, public_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    os.makedirs(os.path.dirname(private_path), exist_ok=True)
    with open(private_path, "wb") as handle:
        handle.write(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
    with open(public_path, "wb") as handle:
        handle.write(
            key.public_key().public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )


def ensure_keypair(private_path, public_path):
    """Generate the RS256 key pair on first run when it is absent."""
    if os.path.exists(private_path) and os.path.exists(public_path):
        return
    print(
        f"[WARNING] JWT key pair not found; generating a new one at "
        f"'{private_path}'. Existing tokens signed by a previous key become invalid.",
        flush=True,
    )
    _generate_rsa_keypair(private_path, public_path)


def _load_key(path, private):
    mode = "rb"
    with open(path, mode) as handle:
        data = handle.read()
    loader = (
        serialization.load_pem_private_key if private else serialization.load_pem_public_key
    )
    if private:
        return loader(data, password=None)
    return loader(data)


ensure_keypair(config["jwt"]["private_key_path"], config["jwt"]["public_key_path"])

_PRIVATE_KEY = _load_key(config["jwt"]["private_key_path"], private=True)
_PUBLIC_KEY = _load_key(config["jwt"]["public_key_path"], private=False)

# Raw private-key bytes, used as the HMAC key for unsubscribe links so they stay
# stable (and unguessable) across restarts without adding another secret file.
with open(config["jwt"]["private_key_path"], "rb") as _handle:
    _PRIVATE_PEM = _handle.read()

_PUBLIC_PEM = _PUBLIC_KEY.public_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PublicFormat.SubjectPublicKeyInfo,
)
# Stable key id derived from the public key; lets the backend pick the right key
# from the JWKS set after a key rotation.
_KID = hashlib.sha256(_PUBLIC_PEM).hexdigest()[:16]


def key_id():
    return _KID


def public_jwks():
    """Return a JWKS document (``{"keys": [jwk]}``) for the current public key."""
    jwk = RSAAlgorithm.to_jwk(_PUBLIC_KEY, as_dict=True)
    jwk.update({"kid": _KID, "use": "sig", "alg": _ALG})
    return {"keys": [jwk]}


# --------------------------------------------------------------------------
# Passwords
# --------------------------------------------------------------------------

def hash_password(password):
    return _ph.hash(password)


def verify_password(password_hash, password):
    try:
        _ph.verify(password_hash, password)
        return True
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
    except Exception:
        return False


# --------------------------------------------------------------------------
# Tokens
# --------------------------------------------------------------------------

def _now():
    return datetime.now(timezone.utc)


def create_access_token(uid, username, role, token_version):
    now = _now()
    claims = {
        "iss": _ISSUER,
        "aud": _AUDIENCE,
        "sub": uid,
        "username": username,
        "role": role,
        "tv": int(token_version),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=_ACCESS_TTL)).timestamp()),
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(claims, _PRIVATE_KEY, algorithm=_ALG, headers={"kid": _KID})


def create_refresh_token():
    """Opaque refresh token plus its jti and sha256 hash for storage."""
    jti = str(uuid.uuid4())
    raw = secrets.token_urlsafe(48)
    return raw, jti, hash_refresh_token(raw)


def hash_refresh_token(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def hash_email_code(code):
    """sha256 of a numeric email verification code, for storage."""
    return hashlib.sha256((code or "").encode("utf-8")).hexdigest()


def generate_numeric_code(length):
    """A cryptographically random numeric code of ``length`` digits."""
    length = max(1, int(length))
    return "".join(secrets.choice("0123456789") for _ in range(length))


def sign_unsubscribe_token(email):
    """Stable HMAC-SHA256 token over an email, keyed by the private signing key."""
    return hmac.new(
        _PRIVATE_PEM, email.strip().lower().encode("utf-8"), hashlib.sha256
    ).hexdigest()


def verify_unsubscribe_token(email, token):
    if not token:
        return False
    return hmac.compare_digest(sign_unsubscribe_token(email), token)


def refresh_expiry():
    return _now() + timedelta(seconds=_REFRESH_TTL)


def access_ttl():
    return _ACCESS_TTL


def decode_access_token(token):
    """Verify a JWT signed by this service. Raises jwt.PyJWTError on failure."""
    return jwt.decode(
        token,
        _PUBLIC_KEY,
        algorithms=[_ALG],
        audience=_AUDIENCE,
        issuer=_ISSUER,
        options={"require": ["exp", "sub"]},
    )


def now_seconds():
    return int(time.time())
