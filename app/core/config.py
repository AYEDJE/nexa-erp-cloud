"""Configuration centralisée de l'application NexaERP Cloud"""
import os

from dotenv import load_dotenv

load_dotenv()

DEFAULT_SECRET_KEY = "nexa_erp_secret_key_change_me_in_production"
# Render définit RENDER=true sur ses serveurs ; ENVIRONMENT=production couvre les autres hébergeurs.
IS_PRODUCTION = bool(os.getenv("RENDER")) or os.getenv("ENVIRONMENT", "").strip().lower() == "production"


def check_secret_key(value: str, production: bool) -> str:
    """La clé par défaut est publique (dépôt Git) : l'utiliser permettrait de forger n'importe quel jeton."""
    if production and (value == DEFAULT_SECRET_KEY or len(value) < 32):
        raise RuntimeError("SECRET_KEY absente, publique ou inférieure à 32 caractères : démarrage refusé en production.")
    return value


SECRET_KEY = check_secret_key(os.getenv("SECRET_KEY", DEFAULT_SECRET_KEY), IS_PRODUCTION)
# En-tête posé par le proxy de confiance et contenant l'adresse réelle du client. Vide = connexion directe.
TRUSTED_IP_HEADER = os.getenv("TRUSTED_IP_HEADER", "cf-connecting-ip" if os.getenv("RENDER") else "").strip()
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60"))
REFRESH_TOKEN_EXPIRE_DAYS = int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "30"))
TEMP_TOKEN_EXPIRE_MINUTES = int(os.getenv("TEMP_TOKEN_EXPIRE_MINUTES", "10"))
RESET_TOKEN_EXPIRE_MINUTES = int(os.getenv("RESET_TOKEN_EXPIRE_MINUTES", "30"))
FRONTEND_URL = os.getenv("FRONTEND_URL", "http://127.0.0.1:5500/frontend").rstrip("/")
CORS_ORIGINS_RAW = os.getenv("CORS_ORIGINS", "")
MAX_FAILED_LOGIN_ATTEMPTS = 5
LOCKOUT_DURATION_MINUTES = 5
SESSION_IDLE_MINUTES = int(os.getenv("SESSION_IDLE_MINUTES", "30"))
MAX_FAILED_LOGIN_ATTEMPTS = int(os.getenv("MAX_FAILED_LOGIN_ATTEMPTS", "5"))
LOCKOUT_DURATION_MINUTES = int(os.getenv("LOCKOUT_DURATION_MINUTES", "5"))
SESSION_IDLE_MINUTES = int(os.getenv("SESSION_IDLE_MINUTES", "30"))

DATA_ENCRYPTION_KEY_VERSION = os.getenv("DATA_ENCRYPTION_KEY_VERSION", "v1").strip()
DATA_ENCRYPTION_KEY = os.getenv("DATA_ENCRYPTION_KEY", "").strip()

PREVIOUS_ENCRYPTION_KEYS_RAW = os.getenv("PREVIOUS_ENCRYPTION_KEYS", "").strip()

RECAPTCHA_SECRET_KEY = os.getenv("RECAPTCHA_SECRET_KEY", "").strip()
HCAPTCHA_SECRET_KEY = os.getenv("HCAPTCHA_SECRET_KEY", "").strip()
AI_PROVIDER = os.getenv("AI_PROVIDER", "huggingface").strip().lower()
AI_API_KEY = os.getenv("AI_API_KEY", "").strip()
AI_API_BASE_URL = os.getenv("AI_API_BASE_URL", "https://api.openai.com/v1").rstrip("/")
AI_MODEL = os.getenv("AI_MODEL", "deepseek-ai/DeepSeek-V4.1-Flash")
AI_TIMEOUT_SECONDS = int(os.getenv("AI_TIMEOUT_SECONDS", "30"))

HF_MODEL = os.getenv("HF_MODEL", AI_MODEL)
HF_TOKEN = os.getenv("HF_TOKEN", "").strip() or (AI_API_KEY if AI_PROVIDER == "huggingface" and AI_API_KEY.startswith("hf_") else "")
HF_DEVICE = os.getenv("HF_DEVICE", "cpu")
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()


def get_cors_origins() -> list[str]:
    origins = [item.strip().rstrip("/") for item in CORS_ORIGINS_RAW.split(",") if item.strip()]
    if FRONTEND_URL:
        origins.append(FRONTEND_URL.rstrip("/"))
        # Autorise aussi l'origine racine (scheme + host) sans sous-chemin éventuel
        parts = FRONTEND_URL.split("/")
        if len(parts) >= 3 and parts[0].startswith("http"):
            origins.append(f"{parts[0]}//{parts[2]}")
    origins.extend(["http://127.0.0.1:5500", "http://localhost:5500", "http://127.0.0.1:3000", "http://localhost:3000"])
    # Déduplication en conservant l'ordre
    seen = set()
    return [o for o in origins if not (o in seen or seen.add(o))]
