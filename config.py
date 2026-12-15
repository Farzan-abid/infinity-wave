"""All settings in one place. The fixed demo date lives ONLY here (CLINIC_TODAY)."""
import os
import datetime as dt

BASE = os.path.dirname(os.path.abspath(__file__))


def _load_env():
    path = os.path.join(BASE, ".env")
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()

CLINIC_TODAY = dt.date.fromisoformat(os.environ.get("CLINIC_TODAY", "2026-12-15"))
CLINIC_NOW_TIME = dt.time.fromisoformat(os.environ.get("CLINIC_NOW_TIME", "09:00"))
CLINIC_NOW = dt.datetime.combine(CLINIC_TODAY, CLINIC_NOW_TIME)
SLOT_MINUTES = 30

DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE, "clinic.db"))
SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me")

# Optional LLM assist (OpenAI-compatible, e.g. OpenRouter). Empty key => rule-based only.
LLM_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://openrouter.ai/api/v1")
LLM_MODEL = os.environ.get("LLM_MODEL", "meta-llama/llama-3.3-70b-instruct:free")

# cosmetic pause between progress messages so they are readable
PROGRESS_DELAY = float(os.environ.get("PROGRESS_DELAY", "0.5"))
