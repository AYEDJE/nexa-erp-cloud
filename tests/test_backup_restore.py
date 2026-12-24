"""Une base vidée doit être rétablie à l'identique, et rien ne doit être écrasé sans accord."""
import copy
import io
import json
import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, insert, select, update

from app.api.rooms import _file_root
from app.core.database import Base, CentralSessionLocal
from app.core.tenant_db import get_tenant_sessionmaker
from app.main import app
from app.models.tenant_registry import TenantUserRegistryORM
from app.services import backup_service as backup

client = TestClient(app, raise_server_exceptions=False)
PWD = "StrongPassword123!"
T = Base.metadata.tables
DATA_TABLES = backup.REPLACED | backup.JOURNALS


def ok(res, code=200):
    assert res.status_code == code, res.text
    return res.json()


def login(email, password=PWD):
    return client.post("/auth/login", data={"username": email, "password": password})


def bearer(email):
    return {"Authorization": f"Bearer {ok(login(email))['access_token']}"}


@pytest.fixture
def company():
    """Une entreprise avec au moins une ligne dans chaque table sauvegardée."""
    tenant = f"sauv-{uuid.uuid4().hex[:8]}"
    email = f"owner-{tenant}@example.com"
    ok(client.post("/auth/register", json={"tenant_id": tenant, "email": email, "password": PWD, "user_type": "admin"}), 201)
    h = bearer(email)

    def post(path, body, code=201):
        return ok(client.post(path, json=body, headers=h), code)

    staff = post("/users/", {"email": f"magasin-{tenant}@example.com", "password": PWD, "role": "stock", "full_name": "Awa"})
    post("/clients/", {"code": "C1", "name": "Client Lomé", "email": "c1@example.com"})
    product = post("/products/", {"name": "Cahier", "price": 500, "stock": 0})
    warehouse = post("/warehouses/", {"name": "Magasin", "code": "lom", "location": "Port"})
    supplier = post("/purchases/suppliers", {"name": "Papeterie"})
    order = post("/purchases/orders", {"supplier_id": supplier["id"], "lines": [
        {"product_id": product["id"], "product_name": "Cahier", "quantity": 10, "unit_price_ht": 250.5, "tva_rate": 18}]})
    ok(client.post(f"/purchases/orders/{order['id']}/confirm", headers=h))
    post("/treasury/movements", {"direction": "in", "amount": 1000, "label": "Apport"})
    invoice = post("/invoices/", {
        "doc_type": "INVOICE", "language": "fr", "payment_terms": "Virement",
        "issuer": {"name": "Nexa", "address": "Lomé", "phone": "9", "email": "a@example.com", "tax_id": "1", "issuing_place": "Lomé"},
        "customer": {"name": "Client Lomé", "address": "Lomé", "phone": "9"},
        "items": [{"product_name": "Cahier", "unit": "u", "quantity": 3, "unit_price_ht": 1000, "tva_rate": 18}]})
    ok(client.post(f"/invoices/{invoice['id']}/payments", json={"method": "cash", "amount": 540}, headers=h))
    room = post("/rooms", {"name": "Projet"})
    post(f"/rooms/{room['id']}/messages", {"content": "Bonjour"})
    uploaded = ok(client.post(f"/rooms/{room['id']}/files", files={"file": ("note.txt", io.BytesIO(b"contenu precieux"), "text/plain")}, headers=h), 201)
    post(f"/rooms/{room['id']}/invitations", {"email": staff["email"]})
    post("/meetings", {"title": "Point hebdo"})

    db = get_tenant_sessionmaker(tenant)()
    try:
        now = datetime.utcnow()
        for name, row in {
            "stock_movements": {"warehouse_id": warehouse["id"], "product_name": "Cahier", "movement_type": "IN", "quantity": 0.4, "created_at": now},
            "security_policies": {"email_enabled": True, "sms_enabled": False, "whatsapp_enabled": False, "telegram_enabled": False, "updated_at": now},
            "security_alerts": {"alert_type": "test", "created_at": now, "user_id": staff["id"]},
            "security_notifications": {"channel": "email", "status": "sent", "created_at": now},
        }.items():
            if not db.execute(select(T[name].c.id)).first():
                db.execute(insert(T[name]).values(tenant_id=tenant, **row))
        db.commit()
    finally:
        db.close()
    content = dump(tenant)
    assert not [name for name in DATA_TABLES if not content[name]], "table sans donnée : le test ne prouverait rien"
    return {"tenant": tenant, "email": email, "headers": h, "staff": staff, "invoice": invoice, "room": room, "file": uploaded}


def dump(tenant, names=DATA_TABLES):
    db = get_tenant_sessionmaker(tenant)()
    try:
        return {n: [dict(r) for r in db.execute(select(T[n]).order_by(T[n].c.id)).mappings()] for n in names}
    finally:
        db.close()


def run(tenant, *statements):
    db = get_tenant_sessionmaker(tenant)()
    try:
        for statement in statements:
            db.execute(statement)
        db.commit()
    finally:
        db.close()


def wipe(tenant, keep_email):
    users = T["users"]
    run(tenant, *[delete(t) for t in reversed(Base.metadata.sorted_tables) if t.name in DATA_TABLES],
        delete(T["password_history"]),
        *[delete(T[n]).where(T[n].c.user_id.in_(select(users.c.id).where(users.c.email != keep_email))) for n in ("user_sessions", "user_devices")],
        delete(users).where(users.c.email != keep_email))


def export(c):
    return ok(client.post("/admin/backups/export", headers=c["headers"]))


def restore(c, snapshot, confirm=None):
    return client.post("/admin/backups/restore", json={"snapshot": snapshot, "confirm": confirm}, headers=c["headers"])


def forge(snapshot, change):
    """Fichier modifié dont l'empreinte a été recalculée : seule la validation du contenu protège."""
    forged = copy.deepcopy(snapshot)
    change(forged)
    forged["metadata"]["checksum"] = backup.snapshot_checksum(forged)
    return forged


def test_every_table_has_a_backup_rule():
    groups = [backup.REPLACED, backup.JOURNALS, {"users"}, backup.EXCLUDED]
    assert set().union(*groups) == set(T)
    assert sum(map(len, groups)) == len(T)


def test_emptied_database_is_restored_identically(company):
    c = company
    before = dump(c["tenant"])
    snapshot = export(c)
    stored = _file_root(c["tenant"]) / snapshot["tables"]["room_files"][0]["storage_name"]
    wipe(c["tenant"], c["email"])
    stored.unlink()
    assert client.get("/invoices/", headers=c["headers"]).json() == []

    result = ok(restore(c, snapshot))
    assert result["status"] == "success"
    assert result["restored_elements"]["invoices"] == 1
    after = dump(c["tenant"])
    for name in backup.REPLACED:
        assert after[name] == before[name], name
    for name in backup.JOURNALS:
        assert all(row in after[name] for row in before[name]), name

    invoice = ok(client.get(f"/invoices/{c['invoice']['id']}", headers=c["headers"]))
    assert invoice["items"][0]["product_name"] == "Cahier"
    file = client.get(f"/rooms/{c['room']['id']}/files/{c['file']['id']}/download", headers=c["headers"])
    assert file.content == b"contenu precieux"
    # Les compteurs d'identifiants repartent après les lignes rétablies.
    ok(client.post("/products/", json={"name": "Stylo", "price": 100, "stock": 0}, headers=c["headers"]), 201)
    ok(client.post("/clients/", json={"code": "C2", "name": "Autre"}, headers=c["headers"]), 201)


def test_file_rewritten_by_a_browser_is_accepted(company):
    """JSON.parse puis JSON.stringify transforment 1000.0 en 1000."""
    snapshot = export(company)
    browser = json.loads(json.dumps(snapshot), parse_float=lambda v: int(float(v)) if float(v).is_integer() else float(v))
    wipe(company["tenant"], company["email"])
    assert ok(restore(company, browser))["restored_elements"]["invoices"] == 1


def test_nothing_is_overwritten_without_confirmation(company):
    c = company
    before = dump(c["tenant"], backup.REPLACED)
    snapshot = export(c)
    ok(client.post("/products/", json={"name": "Nouveau", "price": 10, "stock": 0}, headers=c["headers"]), 201)
    run(c["tenant"], update(T["clients"]).values(name="Modifié"))
    live = dump(c["tenant"], backup.REPLACED)

    first = restore(c, snapshot)
    assert first.status_code == 409
    detail = first.json()["detail"]
    assert detail["changes"]["products"]["removed"] == 1
    assert detail["changes"]["clients"]["changed"] == 1
    assert dump(c["tenant"], backup.REPLACED) == live

    # Une donnée saisie entre l'aperçu et l'accord annule cet accord.
    ok(client.post("/products/", json={"name": "Dernière minute", "price": 10, "stock": 0}, headers=c["headers"]), 201)
    second = restore(c, snapshot, detail["confirm"])
    assert second.status_code == 409
    assert second.json()["detail"]["changes"]["products"]["removed"] == 2

    ok(restore(c, snapshot, second.json()["detail"]["confirm"]))
    assert dump(c["tenant"], backup.REPLACED) == before


def test_accounts_are_recreated_without_password_and_never_overwritten(company):
    c = company
    run(c["tenant"], update(T["users"]).values(two_factor_secret="SECRETTOTP", backup_codes="CODESECOURS"))
    snapshot = export(c)
    text = json.dumps(snapshot)
    for secret in ("hashed_password", "$argon2", "SECRETTOTP", "CODESECOURS", "session_token"):
        assert secret not in text

    staff = c["staff"]["email"]
    wipe(c["tenant"], c["email"])
    central = CentralSessionLocal()
    central.query(TenantUserRegistryORM).filter_by(email=staff).delete()
    central.commit()
    central.close()
    assert ok(restore(c, snapshot))["accounts_to_reset"] == [staff]
    row = next(u for u in dump(c["tenant"], ["users"])["users"] if u["email"] == staff)
    assert row["full_name"] == "Awa" and row["role_id"] and not row["is_two_factor_enabled"]
    assert login(staff).status_code == 401
    assert login(c["email"]).json().get("access_token") or login(c["email"]).json().get("temp_token")
    central = CentralSessionLocal()
    assert central.query(TenantUserRegistryORM).filter_by(email=staff, tenant_id=c["tenant"], is_active=True).count() == 1
    central.close()


def test_restore_does_not_reactivate_a_disabled_account(company):
    snapshot = export(company)
    run(company["tenant"], update(T["users"]).where(T["users"].c.email == company["staff"]["email"]).values(is_active=False))
    ok(restore(company, snapshot))
    row = next(u for u in dump(company["tenant"], ["users"])["users"] if u["email"] == company["staff"]["email"])
    assert not row["is_active"]


def test_journals_only_grow(company):
    c = company
    snapshot = export(c)
    before = dump(c["tenant"], backup.JOURNALS)
    ok(restore(c, snapshot))
    ok(restore(c, snapshot))
    after = dump(c["tenant"], backup.JOURNALS)
    assert after["audit_logs"][:len(before["audit_logs"])] == before["audit_logs"]
    added = [r["action"] for r in after["audit_logs"][len(before["audit_logs"]):]]
    assert added.count("BACKUP_RESTORE") == 2
    assert added.count("BACKUP_EXPORT") == 0  # aucune ligne ancienne rajoutée en double
    assert len(after["security_alerts"]) == len(before["security_alerts"])


def test_users_with_new_ids_keep_their_own_data(company):
    """Après une perte totale, les comptes recréés n'ont plus les mêmes numéros."""
    c = company
    snapshot = export(c)
    staff_id = c["staff"]["id"]
    users = T["users"]
    owner_id = next(u["id"] for u in snapshot["tables"]["users"] if u["email"] == c["email"])
    wipe(c["tenant"], c["email"])
    run(c["tenant"], delete(T["user_sessions"]), delete(T["user_devices"]),
        update(users).where(users.c.email == c["email"]).values(id=staff_id))  # l'admin prend l'ancien numéro d'Awa
    c["headers"] = bearer(c["email"])  # la connexion recrée une politique de sécurité par défaut
    preview = restore(c, snapshot)
    assert preview.status_code == 409
    ok(restore(c, snapshot, preview.json()["detail"]["confirm"]))
    after = dump(c["tenant"], DATA_TABLES | {"users"})
    ids = {u["email"]: u["id"] for u in after["users"]}
    assert ids[c["email"]] == staff_id and ids[c["staff"]["email"]] not in (staff_id, None)
    assert owner_id != staff_id
    assert after["rooms"][0]["created_by"] == ids[c["email"]]
    assert after["room_members"][0]["user_id"] == ids[c["email"]]
    assert any(a["user_id"] == ids[c["staff"]["email"]] for a in after["security_alerts"] if a["alert_type"] == "test")


FORGERIES = {
    "chemin": lambda s: s["tables"]["room_files"][0].update(storage_name="../autre-entreprise/secret.pdf"),
    "super_admin": lambda s: s["tables"]["users"][0].update(user_type="super_admin"),
    "mot_de_passe": lambda s: s["tables"]["users"][0].update(hashed_password="x"),
    "ligne_orpheline": lambda s: s["tables"]["invoice_items"][0].update(invoice_id=999999),
    "type": lambda s: s["tables"]["products"][0].update(price="gratuit"),
    "vide": lambda s: s["tables"]["products"][0].update(name=None),
    "entreprise": lambda s: s["tables"]["products"][0].update(tenant_id="autre"),
    "doublon": lambda s: s["tables"]["products"].append(dict(s["tables"]["products"][0])),
    "table_interdite": lambda s: s["tables"].update(user_sessions=[]),
    "table_absente": lambda s: s["tables"].pop("invoices"),
    "piece_jointe": lambda s: s["files"].update({next(iter(s["files"])): "AAAA"}),
    "version": lambda s: s["metadata"].update(version="9.0.0"),
}


def test_forged_files_are_refused_and_change_nothing(company):
    snapshot = export(company)
    before = dump(company["tenant"], backup.REPLACED | {"users"})
    results = {name: restore(company, forge(snapshot, change), "x").status_code for name, change in FORGERIES.items()}
    assert results == {name: 400 for name in FORGERIES}
    assert dump(company["tenant"], backup.REPLACED | {"users"}) == before


def test_failure_midway_leaves_the_database_untouched(company, monkeypatch):
    c = company
    snapshot = export(c)
    run(c["tenant"], update(T["clients"]).values(name="Modifié"))
    before = dump(c["tenant"], backup.REPLACED | {"users"})
    confirm = restore(c, snapshot).json()["detail"]["confirm"]
    real = backup._insert_rows

    def broken(db, table, rows):
        if table.name == "invoice_items":
            rows = []
        return real(db, table, rows)

    monkeypatch.setattr(backup, "_insert_rows", broken)
    res = restore(c, snapshot, confirm)
    assert res.status_code == 400 and "invoice_items" in res.json()["detail"]
    assert dump(c["tenant"], backup.REPLACED | {"users"}) == before


def test_missing_attachment_is_reported(company):
    name = export(company)["tables"]["room_files"][0]["storage_name"]
    (_file_root(company["tenant"]) / name).unlink()
    snapshot = export(company)
    assert snapshot["metadata"]["files_omitted"] == ["note.txt"]
    assert ok(restore(company, snapshot))["files_missing"] == ["note.txt"]


def test_old_format_announces_a_partial_restore(company):
    c = company
    old = {"metadata": {"version": "2.0.0", "tenant_id": c["tenant"]}, "warehouses": [], "stock_movements": [], "users": [],
           "products": [{"name": "Ancien", "description": None, "price": 1000.0, "stock": 2}],
           "invoices": [{"number": "INV-1", "total_ht": 1000.0, "tax_amount": 180.0, "total_ttc": 1180.0}]}
    old["metadata"]["checksum"] = backup.legacy_checksum(old)
    old["products"][0]["price"] = 1000  # passage par le navigateur
    result = ok(restore(c, old))
    assert result["status"] == "partial"
    assert result["restored_elements"]["products"] == 1
    assert result["not_restored"] == {"invoices": 1}
