import hashlib
import ipaddress
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import bcrypt
import httpx
import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import HTTPException, Request, status
from jose import JWTError, jwt

from app.core.config import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    ALGORITHM,
    REFRESH_TOKEN_EXPIRE_DAYS,
    RESET_TOKEN_EXPIRE_MINUTES,
    SECRET_KEY,
    TEMP_TOKEN_EXPIRE_MINUTES,
    TRUSTED_IP_HEADER,
)

# --- 1. HACHAGE ARGON2ID (avec compatibilité ascendante bcrypt) ---
_ph = PasswordHasher(
    time_cost=3,
    memory_cost=65536,  # 64 Mo
    parallelism=4,
    hash_len=32,
    salt_len=16,
)

COMMON_WEAK_PASSWORDS = {
    "password", "password123", "12345678", "123456789", "1234567890",
    "azerty", "azerty123", "qwerty", "qwerty123", "admin", "admin123",
    "welcome", "welcome123", "nexaerp", "motdepasse", "bonjour123",
    "letmein", "iloveyou", "00000000", "11111111", "abcd1234",
}

RECAPTCHA_SECRET_KEY = os.getenv("RECAPTCHA_SECRET_KEY", "")
HCAPTCHA_SECRET_KEY = os.getenv("HCAPTCHA_SECRET_KEY", "")


def normalize_email(email: str) -> str:
    """E-mail comparé sans tenir compte de la casse ni des espaces."""
    return (email or "").strip().lower()


def get_password_hash(password: str) -> str:
    """Hache un mot de passe avec Argon2id et un sel unique."""
    return _ph.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Vérifie Argon2id en priorité, avec fallback bcrypt pour les anciens comptes."""
    if not plain_password or not hashed_password:
        return False
    if hashed_password.startswith("$argon2"):
        try:
            return _ph.verify(hashed_password, plain_password)
        except (VerifyMismatchError, InvalidHashError, Exception):
            return False
    # Compatibilité ascendante avec les anciens hash bcrypt
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8")[:72],
            hashed_password.encode("utf-8"),
        )
    except Exception:
        return False


def needs_password_rehash(hashed_password: str) -> bool:
    """Indique si un mot de passe doit être migré vers Argon2id au prochain login."""
    if not hashed_password or not hashed_password.startswith("$argon2"):
        return True
    try:
        return _ph.check_needs_rehash(hashed_password)
    except Exception:
        return True


def validate_password_policy(
    password: str,
    email: Optional[str] = None,
    first_name: Optional[str] = None,
    last_name: Optional[str] = None,
    username: Optional[str] = None,
) -> List[str]:
    """Valide la politique avancée de mots de passe. Retourne la liste des erreurs."""
    errors: List[str] = []
    pwd = password or ""
    pwd_lower = pwd.lower()

    if len(pwd) < 12:
        errors.append("Le mot de passe doit contenir au moins 12 caractères.")
    if not re.search(r"[A-Z]", pwd):
        errors.append("Le mot de passe doit contenir au moins une majuscule.")
    if not re.search(r"[a-z]", pwd):
        errors.append("Le mot de passe doit contenir au moins une minuscule.")
    if not re.search(r"\d", pwd):
        errors.append("Le mot de passe doit contenir au moins un chiffre.")
    if not re.search(r"[^A-Za-z0-9]", pwd):
        errors.append("Le mot de passe doit contenir au moins un caractère spécial.")

    if pwd_lower in COMMON_WEAK_PASSWORDS:
        errors.append("Ce mot de passe est trop courant ou compromis.")

    # Répétitions simples (ex: aaaa, 1111)
    if re.search(r"(.)\1{3,}", pwd):
        errors.append("Le mot de passe ne doit pas contenir de répétitions simples de caractères.")

    # Suites prévisibles
    for seq in ("0123", "1234", "2345", "3456", "4567", "5678", "6789", "abcd", "bcde", "cdef", "azerty", "qwerty"):
        if seq in pwd_lower:
            errors.append("Le mot de passe ne doit pas contenir de suite prévisible.")
            break

    # Vérification des informations personnelles (nom, prénom, identifiant, email)
    alnum_pwd = re.sub(r"[^a-z0-9]", "", pwd_lower)
    personal_tokens = set()
    for val in (first_name, last_name, username):
        if val and len(val.strip()) >= 3:
            personal_tokens.add(re.sub(r"[^a-z0-9]", "", val.lower()))
    if email and "@" in email:
        local_part = email.split("@", 1)[0]
        if len(local_part) >= 3:
            personal_tokens.add(re.sub(r"[^a-z0-9]", "", local_part.lower()))

    for token in personal_tokens:
        if token and token in alnum_pwd:
            errors.append("Le mot de passe ne doit pas contenir votre nom, prénom ou identifiant.")
            break

    return errors


def is_password_reused(new_password: str, previous_hashes: List[str]) -> bool:
    """Vérifie que le nouveau mot de passe n'a pas déjà été utilisé."""
    return any(verify_password(new_password, old_h) for old_h in (previous_hashes or []))


def password_reset_fingerprint(hashed_password: str) -> str:
    raw = f"{SECRET_KEY}:{hashed_password or ''}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


def create_password_reset_token(data: dict) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(minutes=RESET_TOKEN_EXPIRE_MINUTES)
    to_encode.update({
        "exp": expire,
        "token_type": "reset_password",
        "jti": str(uuid.uuid4()),
    })
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


# --- 2. VÉRIFICATION CAPTCHA BACKEND (Google reCAPTCHA & hCaptcha) ---
async def verify_captcha_token(
    provider: str,
    token: str,
    remote_ip: Optional[str] = None,
) -> Tuple[bool, str]:
    """Vérifie un jeton Google reCAPTCHA ou hCaptcha côté serveur.

    provider: 'recaptcha' ou 'hcaptcha'
    Retourne (valide, message_erreur).
    """
    if not token:
        return False, "Jeton CAPTCHA manquant."

    prov = (provider or "").strip().lower()
    if prov == "recaptcha":
        if not RECAPTCHA_SECRET_KEY:
            return False, "RECAPTCHA_SECRET_KEY non configurée sur le serveur."
        url = "https://www.google.com/recaptcha/api/siteverify"
        payload = {"secret": RECAPTCHA_SECRET_KEY, "response": token}
    elif prov == "hcaptcha":
        if not HCAPTCHA_SECRET_KEY:
            return False, "HCAPTCHA_SECRET_KEY non configurée sur le serveur."
        url = "https://hcaptcha.com/siteverify"
        payload = {"secret": HCAPTCHA_SECRET_KEY, "response": token}
    else:
        return False, f"Fournisseur CAPTCHA non supporté : {provider}"

    if remote_ip:
        payload["remoteip"] = remote_ip

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(url, data=payload)
            resp.raise_for_status()
            data = resp.json()
            if data.get("success") is True:
                return True, ""
            return False, "Échec de la vérification CAPTCHA ou jeton expiré."
    except httpx.TimeoutException:
        return False, "Service CAPTCHA indisponible (délai dépassé)."
    except Exception:
        return False, "Erreur lors de la vérification CAPTCHA."


# --- 3. GESTION DES JETONS JWT (Access, Refresh & Temp) ---
def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + (
        expires_delta if expires_delta else timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    session_id = to_encode.get("jti") or str(uuid.uuid4())
    to_encode.update({"exp": expire, "token_type": "access", "jti": session_id})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def create_refresh_token(data: dict) -> Tuple[str, str, datetime]:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    jti = str(uuid.uuid4())
    to_encode.update({"exp": expire, "token_type": "refresh", "jti": jti})
    token = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return token, jti, expire


def create_temp_2fa_token(data: dict) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(minutes=TEMP_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire, "token_type": "temp_2fa"})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def decode_jwt_token(token: str) -> dict:
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Jeton invalide ou expiré.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from e


# --- 4. MFA / 2FA - TOTP ---
def generate_2fa_secret() -> str:
    return pyotp.random_base32()


def get_totp_uri(secret: str, email: str, issuer_name: str = "NexaERP Cloud") -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=issuer_name)


def verify_totp_code(secret: str, code: str) -> bool:
    if not secret or not code:
        return False
    return pyotp.TOTP(secret).verify(code.strip().replace(" ", ""), valid_window=1)


def generate_backup_codes(count: int = 8) -> List[str]:
    return [f"{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}" for _ in range(count)]


# --- 5. IDENTIFICATION APPAREIL & IP ---
def get_client_ip(request: Request) -> str:
    """Adresse du client. X-Forwarded-For est modifiable par l'appelant : seul l'en-tête
    configuré (TRUSTED_IP_HEADER), réécrit par le proxy de confiance, est pris en compte."""
    if TRUSTED_IP_HEADER:
        candidate = request.headers.get(TRUSTED_IP_HEADER, "").strip()
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            pass
    return request.client.host if request.client else "127.0.0.1"


def parse_user_agent(ua_string: Optional[str]) -> Dict[str, str]:
    if not ua_string:
        return {"os": "Inconnu", "browser": "Inconnu", "device": "Appareil Inconnu"}
    ua = ua_string.lower()
    if "windows" in ua:
        os_name = "Windows"
    elif "macintosh" in ua or "mac os" in ua:
        os_name = "macOS"
    elif "iphone" in ua or "ipad" in ua:
        os_name = "iOS"
    elif "android" in ua:
        os_name = "Android"
    elif "linux" in ua:
        os_name = "Linux"
    else:
        os_name = "Autre OS"

    if "edg/" in ua or "edge" in ua:
        browser = "Microsoft Edge"
    elif "chrome/" in ua and "safari/" in ua and "edg/" not in ua:
        browser = "Google Chrome"
    elif "firefox/" in ua:
        browser = "Mozilla Firefox"
    elif "safari/" in ua and "chrome" not in ua:
        browser = "Apple Safari"
    elif "opera" in ua or "opr/" in ua:
        browser = "Opera"
    else:
        browser = "Navigateur Web"

    return {"os": os_name, "browser": browser, "device": f"{browser} sur {os_name}"}


def compute_device_fingerprint(ip: str, user_agent: str) -> str:
    raw = f"{ip[:7]}_{user_agent[:40]}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]