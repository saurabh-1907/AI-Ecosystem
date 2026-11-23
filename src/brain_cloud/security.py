"""Security primitives: password hashing, opaque tokens, TOTP 2FA, field encryption, signed cookies.

* Passwords: Argon2id (OWASP's first choice; argon2-cffi), with transparent
  upgrade of legacy scrypt hashes on the next successful login.
* Opaque tokens (sessions, API tokens, links): 256-bit random, stored as SHA-256
  digests (a fast hash is appropriate for high-entropy secrets).
* TOTP (RFC 6238) with replay protection; TOTP seeds are encrypted at rest
  (Fernet: AES-128-CBC + HMAC-SHA256) so a database leak does not bypass 2FA.
* HMAC-signed short-lived values for the SSO state cookie.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
import urllib.parse

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1  # legacy hashes only (verified, then upgraded)
# OWASP Password Storage Cheat Sheet: Argon2id, m >= 19 MiB, t >= 2, p = 1. We use 64 MiB, t = 3.
_ph = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=1, hash_len=32, salt_len=16)
_DUMMY_HASH = _ph.hash("timing-equaliser-not-a-password")
MIN_PASSWORD = 12
COMMON = {
    "password1234", "123456789012", "qwertyuiop12", "letmein12345", "welcome12345", "iloveyou1234",
    "administrator", "passwordpassword", "changeme1234", "000000000000", "111111111111", "abc123abc123",
}


# --------------------------------------------------------------------------- passwords


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        # Burn comparable time so unknown and SSO-only accounts are not distinguishable by timing.
        try:
            _ph.verify(_DUMMY_HASH, password + "x")
        except VerificationError:
            pass
        return False
    if stored.startswith("scrypt$"):
        return _verify_scrypt(password, stored)
    try:
        return _ph.verify(stored, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(stored: str | None) -> bool:
    if not stored:
        return False
    if stored.startswith("scrypt$"):
        return True
    try:
        return _ph.check_needs_rehash(stored)
    except InvalidHashError:
        return True


def _verify_scrypt(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        cand = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(cand, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


# --------------------------------------------------------------------------- field encryption


class FieldCipher:
    """Encrypts small secrets stored in the database (TOTP seeds).

    The key comes from ENCRYPTION_KEY (a Fernet key) or is derived from SECRET_KEY
    with HKDF. Values are prefixed with ``enc1:`` so plaintext legacy values are
    still readable and get re-encrypted on the next write.
    """

    PREFIX = "enc1:"

    def __init__(self, secret_key: str, encryption_key: str = ""):
        if encryption_key:
            key = encryption_key.encode()
        else:
            raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"enterprise-brain/field-encryption/v1", info=b"totp").derive(secret_key.encode())
            key = base64.urlsafe_b64encode(raw)
        self._f = Fernet(key)

    def encrypt(self, value: str | None) -> str | None:
        if value is None:
            return None
        return self.PREFIX + self._f.encrypt(value.encode()).decode()

    def decrypt(self, value: str | None) -> str | None:
        if not value:
            return value
        if not value.startswith(self.PREFIX):
            return value  # legacy plaintext
        try:
            return self._f.decrypt(value[len(self.PREFIX):].encode()).decode()
        except InvalidToken as exc:
            raise RuntimeError("cannot decrypt a stored secret: ENCRYPTION_KEY/SECRET_KEY changed") from exc


def password_problem(password: str, email: str = "") -> str | None:
    if len(password) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if len(password) > 256:
        return "Use at most 256 characters."
    low = password.lower()
    if low in COMMON or len(set(low)) < 5:
        return "That password is too common or repetitive."
    if email and low == email.lower() or (email and email.split("@")[0].lower() in low and len(email.split("@")[0]) > 3):
        return "Don't use your email address in your password."
    return None


# --------------------------------------------------------------------------- opaque tokens


def new_token(prefix: str = "") -> str:
    return prefix + secrets.token_urlsafe(32)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def safe_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


# --------------------------------------------------------------------------- TOTP (RFC 6238)


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(secret: str, counter: int, digits: int = 6) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[off : off + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return str(code).zfill(digits)


def totp_now(secret: str, at: float | None = None, step: int = 30) -> str:
    return _hotp(secret, int((at or time.time()) // step))


def verify_totp(secret: str, code: str, last_counter: int = 0, window: int = 1, at: float | None = None) -> int | None:
    """Return the matched counter (to store and prevent replay) or None."""
    code = "".join(c for c in (code or "") if c.isdigit())
    if len(code) != 6:
        return None
    now = int((at or time.time()) // 30)
    for counter in range(now - window, now + window + 1):
        if counter > last_counter and hmac.compare_digest(_hotp(secret, counter), code):
            return counter
    return None


def totp_uri(secret: str, account: str, issuer: str) -> str:
    label = urllib.parse.quote(f"{issuer}:{account}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={urllib.parse.quote(issuer)}&algorithm=SHA1&digits=6&period=30"


def new_recovery_codes(n: int = 10) -> list[str]:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return ["".join(secrets.choice(alphabet) for _ in range(4)) + "-" + "".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(n)]


def normalise_recovery(code: str) -> str:
    c = (code or "").strip().lower().replace(" ", "")
    return c if "-" in c else (c[:4] + "-" + c[4:] if len(c) == 8 else c)


# --------------------------------------------------------------------------- signed values


def sign(data: dict, key: str, max_age: int) -> str:
    payload = dict(data, exp=int(time.time()) + max_age)
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    mac = hmac.new(key.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return f"{raw}.{mac}"


def unsign(value: str, key: str) -> dict | None:
    try:
        raw, mac = value.rsplit(".", 1)
    except (ValueError, AttributeError):
        return None
    good = hmac.new(key.encode(), raw.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good, mac):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except ValueError:
        return None
    if data.get("exp", 0) < time.time():
        return None
    return data


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge
