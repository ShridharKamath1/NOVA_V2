"""Security primitives: password hashing (scrypt), tokens, sanitization, rate limiting."""
import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
import unicodedata
from collections import deque

# scrypt parameters (RFC 7914 / OWASP-recommended interactive minimum using stdlib).
SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_SALT_BYTES = 16

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,32}$")
CONVERSATION_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
CONTROL_CHARS_NO_NEWLINE_RE = re.compile(r"[\x00-\x1f\x7f]")
CONTROL_CHARS_WITH_NEWLINE_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

COMMON_WEAK_PASSWORDS = frozenset({
    "password", "password123", "password123!", "123456789012", "qwerty123456",
    "admin123456", "admin123456!", "letmein12345", "welcome12345", "changeme1234",
    "nova12345678", "novaassistant", "iloveyou1234", "monkey123456",
})


def hash_password(password: str) -> str:
    """Hash a password with per-user CSPRNG salt using stdlib scrypt."""
    if not isinstance(password, str) or not password:
        raise ValueError("Password must be a non-empty string.")
    salt = secrets.token_bytes(SCRYPT_SALT_BYTES)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    hash_b64 = base64.b64encode(derived).decode("ascii")
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt_b64}${hash_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time verification of a password against a stored scrypt hash."""
    if not isinstance(password, str) or not isinstance(stored_hash, str):
        return False
    parts = stored_hash.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4].encode("ascii"), validate=True)
        expected = base64.b64decode(parts[5].encode("ascii"), validate=True)
        if n < 1024 or n > 1048576 or (n & (n - 1)) != 0 or r < 1 or p < 1:
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
        )
    except Exception:
        return False
    return hmac.compare_digest(derived, expected)


# Used to equalize timing when a username does not exist.
DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(24))


def validate_password_policy(password: str) -> None:
    """Raise ValueError with a safe message if password is too weak."""
    if not isinstance(password, str):
        raise ValueError("Password must be a string.")
    if len(password) < 12:
        raise ValueError("Password must be at least 12 characters long.")
    if len(password) > 128:
        raise ValueError("Password must be at most 128 characters long.")
    if password.strip().lower() in COMMON_WEAK_PASSWORDS:
        raise ValueError("That password is too common. Please choose a stronger password.")
    if len(set(password)) < 5:
        raise ValueError("Password must contain more varied characters.")
    classes = sum([
        any(c.islower() for c in password),
        any(c.isupper() for c in password),
        any(c.isdigit() for c in password),
        any(not c.isalnum() and not c.isspace() for c in password),
    ])
    if classes < 3:
        raise ValueError("Password must include at least 3 of: lowercase, uppercase, numbers, and symbols.")


def normalize_username(username: str) -> str:
    if not isinstance(username, str):
        raise ValueError("Username must be a string.")
    cleaned = username.strip().lower()
    if not USERNAME_RE.fullmatch(cleaned):
        raise ValueError("Username must be 3-32 characters using only letters, numbers, '.', '_', or '-'.")
    return cleaned


def validate_conversation_id(conversation_id: str) -> str:
    if not isinstance(conversation_id, str) or not CONVERSATION_ID_RE.fullmatch(conversation_id):
        raise ValueError("Invalid conversation ID.")
    return conversation_id


def sanitize_text(value: str, max_len: int, allow_newlines: bool = True) -> str:
    """Normalize Unicode and strip unsafe ASCII control chars (preserves tabs/newlines when allowed)."""
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFC", value)
    pattern = CONTROL_CHARS_WITH_NEWLINE_RE if allow_newlines else CONTROL_CHARS_NO_NEWLINE_RE
    text = pattern.sub("", text)
    if len(text) > max_len:
        text = text[:max_len]
    return text.strip()


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    if not isinstance(a, str) or not isinstance(b, str):
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def is_allowed_origin(origin: str, allowed_origins: list) -> bool:
    if not origin:
        return True
    normalized = origin.strip().rstrip("/")
    return any(constant_time_equals(normalized, allowed) for allowed in allowed_origins)


class RateLimiter:
    """Thread-safe, memory-bounded sliding-window rate limiter."""

    def __init__(self, max_keys: int = 10000):
        self._lock = threading.Lock()
        self._buckets = {}
        self._max_keys = max_keys
        self._last_prune = time.monotonic()

    def _prune(self, now: float) -> None:
        stale = []
        for k, (dq, window) in self._buckets.items():
            cutoff = now - window
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if not dq:
                stale.append(k)
        for k in stale:
            self._buckets.pop(k, None)
        if len(self._buckets) > self._max_keys:
            # Drop oldest keys to keep memory bounded under flood attacks.
            overflow = len(self._buckets) - self._max_keys
            for k in list(self._buckets.keys())[:overflow]:
                self._buckets.pop(k, None)
        self._last_prune = now

    def check(self, scope: str, key: str, limit: int, window_seconds: int):
        """Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        bucket_key = f"{scope}:{key}"
        cutoff = now - window_seconds
        with self._lock:
            if now - self._last_prune > 60 or len(self._buckets) >= self._max_keys:
                self._prune(now)
            entry = self._buckets.get(bucket_key)
            if entry is None:
                dq = deque()
                self._buckets[bucket_key] = (dq, window_seconds)
            else:
                dq, _ = entry
                self._buckets[bucket_key] = (dq, window_seconds)
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, int(window_seconds - (now - dq[0])) + 1)
                return False, retry_after
            dq.append(now)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
