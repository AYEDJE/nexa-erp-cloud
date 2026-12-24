"""Environnement de test isolé : bases jetables, aucune clé réelle, aucun appel réseau."""
import os
import tempfile

import pytest

_workdir = tempfile.mkdtemp(prefix="nexa-tests-").replace("\\", "/")
os.environ.update({
    # NEXA_TEST_DATABASE_URL permet de rejouer la suite sur un PostgreSQL jetable.
    "DATABASE_URL": os.getenv("NEXA_TEST_DATABASE_URL") or f"sqlite:///{_workdir}/erp.db",
    "CENTRAL_DATABASE_URL": os.getenv("NEXA_TEST_DATABASE_URL") or f"sqlite:///{_workdir}/central.db",
    "ROOM_UPLOAD_DIR": f"{_workdir}/rooms",
    "SECRET_KEY": "cle-de-test-uniquement-0123456789abcdef",
    "NEXA_SETUP_KEY": "cle-de-mise-en-service-de-test",
    "SESSION_IDLE_MINUTES": "30",
    # Valeurs vides : un .env local ne doit jamais déclencher un envoi pendant les tests.
    "SECURITY_SMTP_HOST": "", "SECURITY_SMS_WEBHOOK_URL": "", "WHATSAPP_TOKEN": "",
    "TELEGRAM_BOT_TOKEN": "", "HF_TOKEN": "", "AI_API_KEY": "",
    "RECAPTCHA_SECRET_KEY": "", "HCAPTCHA_SECRET_KEY": "", "TRUSTED_IP_HEADER": "",
})
os.environ.pop("RENDER", None)


@pytest.fixture(autouse=True)
def central_registry():
    """Crée le registre central (le lifespan ne s'exécute pas avec TestClient(app)) et vide le
    journal des connexions : tous les tests partagent la même adresse IP."""
    from app.core.database import CentralSessionLocal, ensure_central_schema
    from app.models.tenant_registry import SaasLoginEventORM
    from app.services.saas_platform_service import ensure_platform_defaults

    ensure_central_schema()
    ensure_platform_defaults()
    db = CentralSessionLocal()
    try:
        db.query(SaasLoginEventORM).delete()
        db.commit()
    finally:
        db.close()
    yield
