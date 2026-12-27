"""Central configuration. Everything can be overridden from backend/.env"""
import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env", override=True)

GROQ_KEY = os.getenv("GROQ_API_KEY", "")

ASSISTANT_NAME = os.getenv("ASSISTANT_NAME", "Nova")
HOME_CITY = os.getenv("HOME_CITY", "Mangalore")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")

DATA_DIR = Path(os.getenv("ASSISTANT_DATA_DIR", Path.home() / ".nova"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

# Comma-separated list. Add your deployed frontend URL here in production.
CORS_ORIGINS = [
    o.strip()
    for o in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
    if o.strip()
]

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
