"""Central configuration. Environment variables take precedence over backend/.env."""
import os
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
# override=False ensures real environment variables (CI/production secrets) are never overwritten by .env.
load_dotenv(BASE_DIR / ".env", override=False)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _parse_cors_origins(raw: str) -> list:
    origins = []
    for item in raw.split(","):
        origin = item.strip().rstrip("/")
        if not origin:
            continue
        if origin == "*":
            raise ValueError("Wildcard '*' is not allowed in CORS_ORIGINS when credentials are enabled.")
        parsed = urlparse(origin)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.path or parsed.query or parsed.fragment:
            raise ValueError(f"Invalid origin in CORS_ORIGINS: {origin!r}")
        normalized = f"{parsed.scheme}://{parsed.netloc}"
        if normalized not in origins:
            origins.append(normalized)
    return origins or ["http://127.0.0.1:5173"]


def _parse_hosts(raw: str) -> list:
    hosts = []
    for item in raw.split(","):
        host = item.strip().lower()
        if not host:
            continue
        if host == "*":
            raise ValueError("Wildcard '*' is not allowed in ALLOWED_HOSTS.")
        if host not in hosts:
            hosts.append(host)
    return hosts or ["localhost", "127.0.0.1"]


GROQ_KEY = os.getenv("GROQ_API_KEY", "").strip()

ASSISTANT_NAME = os.getenv("ASSISTANT_NAME", "Nova").strip()[:40] or "Nova"
HOME_CITY = os.getenv("HOME_CITY", "Mangalore").strip()[:60] or "Mangalore"
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b").strip()[:80] or "openai/gpt-oss-120b"

DATA_DIR = Path(os.getenv("ASSISTANT_DATA_DIR", str(Path.home() / ".nova"))).expanduser().resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "nova.db"

# Security defaults: safe/locked down out of the box.
API_DEBUG = _env_bool("API_DEBUG", False)
COOKIE_SECURE = _env_bool("COOKIE_SECURE", False)
ALLOW_SIGNUP = _env_bool("ALLOW_SIGNUP", False)
ENABLE_BROWSER_TOOLS = _env_bool("ENABLE_BROWSER_TOOLS", False)

SESSION_COOKIE_NAME = "nova_session"
SESSION_TTL_HOURS = _env_int("SESSION_TTL_HOURS", 24, 1, 720)
MAX_REQUEST_BYTES = _env_int("MAX_REQUEST_BYTES", 65536, 4096, 1048576)
MAX_CONCURRENT_STREAMS_PER_USER = _env_int("MAX_CONCURRENT_STREAMS_PER_USER", 3, 1, 10)
MAX_CONCURRENT_STREAMS_GLOBAL = _env_int("MAX_CONCURRENT_STREAMS_GLOBAL", 16, 1, 100)

CORS_ORIGINS = _parse_cors_origins(
    os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
)
ALLOWED_HOSTS = _parse_hosts(
    os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1,testserver")
)

# Optional first-run admin bootstrap (used ONLY when no users exist in the DB).
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "").strip()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

PERSONAS = {
    "friendly": {
        "label": "Friendly",
        "style": "Warm, upbeat and encouraging. Sound like a helpful companion, never robotic.",
    },
    "professional": {
        "label": "Professional",
        "style": "Calm, precise and polished. Give structured, accurate answers without casual language.",
    },
    "tutor": {
        "label": "Tutor",
        "style": "A patient teacher who explains concepts step by step using simple examples and analogies, and checks understanding.",
    },
    "witty": {
        "label": "Witty",
        "style": "Playful with dry humor, concise, and always genuinely useful and respectful.",
    },
}
