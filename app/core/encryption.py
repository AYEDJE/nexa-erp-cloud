"""Chiffrement authentifié AES-256-GCM des données personnelles (Point 9).

Garantit le cycle complet :
Chiffrer -> Stocker -> Déployer -> Redémarrer -> Migrer -> Sauvegarder -> Restaurer -> Déchiffrer.
"""
import base64
import os
from typing import Dict, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import (
    DATA_ENCRYPTION_KEY,
    DATA_ENCRYPTION_KEY_VERSION,
    PREVIOUS_ENCRYPTION_KEYS_RAW,
)


def _decode_key(b64_key: str, label: str) -> bytes:
    try:
        key = base64.b64decode(b64_key)
    except Exception as exc:
        raise RuntimeError(f"Clé de chiffrement invalide ({label}) : Base64 attendu.") from exc
    if len(key) != 32:
        raise RuntimeError(f"Clé de chiffrement invalide ({label}) : 32 octets requis pour AES-256-GCM.")
    return key


def _load_keyring() -> Dict[str, bytes]:
    """Charge la clé active et les anciennes clés pour assurer la continuité lors des rotations."""
    keyring: Dict[str, bytes] = {}
    if DATA_ENCRYPTION_KEY:
        keyring[DATA_ENCRYPTION_KEY_VERSION] = _decode_key(DATA_ENCRYPTION_KEY, DATA_ENCRYPTION_KEY_VERSION)

    if PREVIOUS_ENCRYPTION_KEYS_RAW:
        for entry in PREVIOUS_ENCRYPTION_KEYS_RAW.split(","):
            entry = entry.strip()
            if not entry or ":" not in entry:
                continue
            ver, b64_k = entry.split(":", 1)
            keyring[ver.strip()] = _decode_key(b64_k.strip(), ver.strip())
    return keyring


def encrypt_pii(plaintext: Optional[str], *, tenant_id: str) -> Optional[str]:
    """Chiffre une donnée personnelle avec AES-256-GCM.

    - Utilise `tenant_id` comme AAD (Associated Authenticated Data) :
      impossible de copier une valeur chiffrée du tenant A vers le tenant B.
    - Retourne le format versionné : `<version>:<nonce_b64>:<ciphertext_b64>`.
    """
    if plaintext is None or plaintext == "":
        return plaintext
    if not DATA_ENCRYPTION_KEY:
        raise RuntimeError(
            "DATA_ENCRYPTION_KEY absente. Aucune clé éphémère n'est générée automatiquement "
            "pour éviter toute perte de lisibilité des données."
        )

    key = _decode_key(DATA_ENCRYPTION_KEY, DATA_ENCRYPTION_KEY_VERSION)
    aesgcm = AESGCM(key)
    nonce = os.urandom(12)  # 96 bits recommandé pour GCM
    aad = f"tenant:{tenant_id}".encode("utf-8")
    ct = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), aad)

    nonce_b64 = base64.b64encode(nonce).decode("ascii")
    ct_b64 = base64.b64encode(ct).decode("ascii")
    return f"{DATA_ENCRYPTION_KEY_VERSION}:{nonce_b64}:{ct_b64}"


def decrypt_pii(token: Optional[str], *, tenant_id: str) -> Optional[str]:
    """Déchiffre une donnée personnelle chiffrée avec `encrypt_pii`.

    Supporte les anciennes versions de clés si présentes dans PREVIOUS_ENCRYPTION_KEYS.
    """
    if token is None or token == "":
        return token
    parts = token.split(":", 2)
    if len(parts) != 3:
        # Donnée héritée non encore chiffrée (migration progressive)
        return token

    version, nonce_b64, ct_b64 = parts
    keyring = _load_keyring()
    key = keyring.get(version)
    if not key:
        raise RuntimeError(f"Clé de chiffrement introuvable pour la version '{version}'.")

    try:
        nonce = base64.b64decode(nonce_b64)
        ct = base64.b64decode(ct_b64)
        aad = f"tenant:{tenant_id}".encode("utf-8")
        plaintext = AESGCM(key).decrypt(nonce, ct, aad)
        return plaintext.decode("utf-8")
    except InvalidTag as exc:
        raise ValueError("Échec d'intégrité AES-GCM : donnée altérée ou tenant incorrect.") from exc


def mask_pii(value: Optional[str], visible_end: int = 4) -> str:
    """Masque une donnée sensible pour l'affichage interface (ex: ******1234)."""
    if not value:
        return ""
    if len(value) <= visible_end:
        return "*" * len(value)
    return ("*" * (len(value) - visible_end)) + value[-visible_end:]