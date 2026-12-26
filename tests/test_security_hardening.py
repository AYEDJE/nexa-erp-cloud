"""Tests d'attaque : chaque test reproduit un contournement constaté lors de l'audit."""
import io
import uuid

import pyotp
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.core.database import CentralSessionLocal
from app.core.tenant_db import get_tenant_sessionmaker
from app.main import app
from app.models.tenant_registry import CompanyRegistryORM, SaasAuditLogORM, SaasSuperAdminORM

client = TestClient(app, raise_server_exceptions=False)
PWD = "StrongPassword123!"


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def login(email, password=PWD, **headers):
    return client.post("/auth/login", data={"username": email, "password": password}, headers=headers)


def company(prefix="secu"):
    tenant = f"{prefix}-{uuid.uuid4().hex[:8]}"
    email = f"owner-{tenant}@example.com"
    res = client.post("/auth/register", json={"tenant_id": tenant, "email": email, "password": PWD, "user_type": "admin"})
    assert res.status_code == 201, res.text
    return tenant, email, bearer(login(email).json()["access_token"])


def collaborator(admin, role):
    email = f"{role}-{uuid.uuid4().hex[:8]}@example.com"
    res = client.post("/users/", json={"email": email, "password": PWD, "role": role}, headers=admin)
    assert res.status_code == 201, res.text
    body = login(email).json()
    return res.json()["id"], email, bearer(body["access_token"]), body


def invoice(headers, doc_type="INVOICE", name="Client A", email=None):
    res = client.post("/invoices/", json={
        "doc_type": doc_type, "language": "fr", "payment_terms": "Virement",
        "issuer": {"name": "Nexa", "address": "Lomé", "phone": "9", "email": "a@example.com", "tax_id": "1", "issuing_place": "Lomé"},
        "customer": {"name": name, "address": "Lomé", "phone": "9", "email": email},
        "items": [{"product_name": "Prestation", "unit": "u", "quantity": 1, "unit_price_ht": 1000, "tva_rate": 18}],
    }, headers=headers)
    assert res.status_code == 201, res.text
    return res.json()


@pytest.fixture
def platform_admin():
    db = CentralSessionLocal()
    try:
        db.query(SaasSuperAdminORM).delete()
        db.commit()
    finally:
        db.close()
    import os
    email = f"root-{uuid.uuid4().hex[:6]}@example.com"
    res = client.post("/saas/bootstrap", json={"email": email, "password": PWD}, headers={"X-Setup-Key": os.environ["NEXA_SETUP_KEY"]})
    assert res.status_code == 201, res.text
    return email


# --- Force brute (point 8) ---

def test_forged_forwarded_header_does_not_bypass_ip_block():
    _, email, _ = company()
    for i in range(5):
        login(email, "mauvais", **{"X-Forwarded-For": f"10.0.0.{i}"})
    db = CentralSessionLocal()
    try:
        from app.models.tenant_registry import SaasLoginEventORM
        ips = {e.ip_address for e in db.query(SaasLoginEventORM).filter_by(success=False).all()}
    finally:
        db.close()
    assert ips == {"testclient"}


def test_unknown_emails_are_counted_by_ip():
    for i in range(5):
        login(f"inconnu{i}@example.com", "mauvais")
    blocked = login("inconnu9@example.com", "mauvais")
    assert blocked.status_code == 429
    assert 0 < int(blocked.headers["retry-after"]) <= 300


def test_attempts_spread_over_companies_are_blocked():
    targets = [company()[1] for _ in range(3)]
    for i in range(5):
        login(targets[i % 3], "mauvais")
    assert login(targets[0]).status_code == 429


def test_own_success_does_not_reset_failures_on_other_accounts():
    _, mine, _ = company()
    for i in range(4):
        login(f"cible{i}@example.com", "mauvais")
    assert login(mine).status_code == 200
    login("cible5@example.com", "mauvais")
    assert login("cible6@example.com", "mauvais").status_code == 429


def test_block_is_lifted_after_five_minutes():
    from datetime import timedelta
    from app.models.tenant_registry import SaasLoginEventORM
    _, email, _ = company()
    for i in range(5):
        login(f"nul{i}@example.com", "mauvais")
    assert login(email).status_code == 429
    db = CentralSessionLocal()
    try:
        for event in db.query(SaasLoginEventORM).filter_by(success=False):
            event.created_at -= timedelta(minutes=5, seconds=1)
        db.commit()
    finally:
        db.close()
    assert login(email).status_code == 200


def test_super_admin_login_is_rate_limited(platform_admin):
    for _ in range(5):
        client.post("/saas/login", json={"email": platform_admin, "password": "mauvais"})
    assert client.post("/saas/login", json={"email": platform_admin, "password": PWD}).status_code == 429


def test_second_factor_cannot_be_brute_forced():
    _, email, admin = company()
    secret = client.post("/auth/2fa/setup", headers=admin).json()["secret"]
    assert client.post("/auth/2fa/enable", json={"code": pyotp.TOTP(secret).now()}, headers=admin).status_code == 200
    temp = login(email).json()["temp_token"]
    for _ in range(5):
        client.post("/auth/2fa/verify-login", json={"temp_token": temp, "code": "abcdef"})
    res = client.post("/auth/2fa/verify-login", json={"temp_token": temp, "code": pyotp.TOTP(secret).now()})
    assert res.status_code in (403, 429)


def test_active_second_factor_cannot_be_replaced_without_code():
    _, _, admin = company()
    secret = client.post("/auth/2fa/setup", headers=admin).json()["secret"]
    client.post("/auth/2fa/enable", json={"code": pyotp.TOTP(secret).now()}, headers=admin)
    assert client.post("/auth/2fa/setup", headers=admin).status_code == 409


# --- Sessions et droits (points 7 et 10) ---

def test_deactivated_user_loses_access_immediately():
    _, _, admin = company()
    uid, _, staff, body = collaborator(admin, "stock")
    assert client.get("/products/", headers=staff).status_code == 200
    assert client.patch(f"/users/{uid}", json={"is_active": False}, headers=admin).status_code == 200
    assert client.get("/products/", headers=staff).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": body["refresh_token"]}).status_code == 401


def test_demoted_admin_loses_admin_rights_immediately():
    _, _, admin = company()
    uid, _, deputy, _ = collaborator(admin, "admin")
    assert client.get("/users/", headers=deputy).status_code == 200
    assert client.patch(f"/users/{uid}", json={"user_type": "staff"}, headers=admin).status_code == 200
    assert client.get("/users/", headers=deputy).status_code == 403


def test_clients_and_search_follow_role_permissions():
    _, _, admin = company()
    client.post("/clients/", json={"code": "C1", "name": "Client Secret"}, headers=admin)
    invoice(admin, name="Client Secret")
    client.post("/products/", json={"name": "Secret produit", "price": 1}, headers=admin)
    _, _, stock, _ = collaborator(admin, "stock")
    assert client.get("/clients/", headers=stock).status_code == 403
    found = client.get("/search/?q=Secret", headers=stock).json()["results"]
    assert found["invoices"] == []
    assert len(found["products"]) == 1


def test_external_customer_only_sees_own_invoices():
    _, _, admin = company()
    _, email, external, _ = collaborator(admin, "client_ext")
    other = invoice(admin, name="Concurrent", email="concurrent@example.com")
    own = invoice(admin, name="Moi", email=email)
    assert [row["id"] for row in client.get("/invoices/", headers=external).json()] == [own["id"]]
    assert client.get(f"/invoices/{other['id']}", headers=external).status_code == 404
    assert client.get(f"/invoices/{other['id']}/pdf", headers=external).status_code == 404
    assert client.get(f"/invoices/{own['id']}/pdf", headers=external).status_code == 200
    assert client.post("/ai/query", json={"prompt": "CA ?"}, headers=external).status_code == 403


def test_staff_without_role_has_no_write_access_to_finance():
    _, _, admin = company()
    email = f"sansrole-{uuid.uuid4().hex[:6]}@example.com"
    assert client.post("/users/", json={"email": email, "password": PWD, "user_type": "staff"}, headers=admin).status_code == 201
    staff = bearer(login(email).json()["access_token"])
    assert client.get("/treasury/overview", headers=staff).status_code == 403


def test_each_action_needs_its_own_permission():
    from app.models.rbac import PermissionORM, RoleORM
    tenant, _, admin = company()
    _, _, stock, _ = collaborator(admin, "stock")
    db = get_tenant_sessionmaker(tenant)()
    try:
        role = db.query(RoleORM).filter_by(name="Responsable des Stocks et Magasinier").one()
        db.query(PermissionORM).filter_by(role_id=role.id, module_name="stocks").update({"can_create": False})
        db.commit()
    finally:
        db.close()
    assert client.post("/products/", json={"name": "X", "price": 1}, headers=stock).status_code == 403


def test_finance_role_can_use_the_assistant():
    _, _, admin = company()
    _, _, finance, _ = collaborator(admin, "finance")
    assert client.post("/ai/query", json={"prompt": "Bonjour"}, headers=finance).status_code == 200


# --- Mots de passe et Super Admin (points 6 et 10) ---

def test_password_policy_applies_to_admin_created_users():
    _, _, admin = company()
    res = client.post("/users/", json={"email": "faible@example.com", "password": "password123", "role": "stock"}, headers=admin)
    assert res.status_code == 422


def test_company_suspension_is_audited(platform_admin):
    tenant, _, _ = company()
    root = bearer(client.post("/saas/login", json={"email": platform_admin, "password": PWD}).json()["access_token"])
    assert client.patch(f"/saas/companies/{tenant}/status", json={"status": "suspended", "reason": "Impayé"}, headers=root).status_code == 200
    db = CentralSessionLocal()
    try:
        row = db.query(SaasAuditLogORM).filter_by(tenant_id=tenant, action="company_status_changed").one()
        assert row.actor_email == platform_admin
        assert "active" in row.detail and "suspended" in row.detail and "Impayé" in row.detail
    finally:
        db.close()


def register(tenant):
    return client.post("/auth/register", json={
        "tenant_id": tenant, "email": f"intrus-{uuid.uuid4().hex[:8]}@example.com", "password": PWD, "user_type": "admin"})


def test_registration_refuses_identifier_sharing_a_database_name():
    tenant, _, _ = company()
    assert register(tenant.replace("-", "_")).status_code == 409


def test_registration_never_adopts_a_leftover_database():
    tenant, _, _ = company()
    db = CentralSessionLocal()
    try:
        db.query(CompanyRegistryORM).filter_by(tenant_id=tenant).delete()
        db.commit()
    finally:
        db.close()
    assert register(tenant).status_code == 409


def test_default_secret_key_is_refused_in_production():
    from app.core.config import DEFAULT_SECRET_KEY, check_secret_key
    with pytest.raises(RuntimeError):
        check_secret_key(DEFAULT_SECRET_KEY, production=True)
    with pytest.raises(RuntimeError):
        check_secret_key("trop-courte", production=True)
    check_secret_key("k" * 32, production=True)


# --- PDF (point 12) ---

@pytest.mark.parametrize("doc_type,title", [
    ("INVOICE", "FACTURE N"), ("QUOTE", "DEVIS"), ("PROFORMA", "FACTURE PRO FORMA"),
    ("DELIVERY_NOTE", "BON DE LIVRAISON"), ("CREDIT_NOTE", "FACTURE D'AVOIR"),
])
def test_pdf_title_matches_document_type(doc_type, title):
    _, _, admin = company()
    doc = invoice(admin, doc_type)
    pdf = client.get(f"/invoices/{doc['id']}/pdf", headers=admin)
    assert title in PdfReader(io.BytesIO(pdf.content)).pages[0].extract_text()


def test_pdf_accepts_special_characters():
    _, _, admin = company()
    doc = invoice(admin, name="Dupont <SARL & Fils </b>")
    pdf = client.get(f"/invoices/{doc['id']}/pdf", headers=admin)
    assert pdf.status_code == 200
    assert "Dupont <SARL & Fils </b>" in PdfReader(io.BytesIO(pdf.content)).pages[0].extract_text()
