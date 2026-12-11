# migrate_clients.py — à lancer une seule fois : python migrate_clients.py
from sqlalchemy import create_engine

from app.core.database import SessionLocal, ensure_central_schema
from app.models.client import ClientORM
from app.models.tenant_registry import CompanyRegistryORM
from app.core.tenant_db import get_tenant_database_url

ensure_central_schema()

central = SessionLocal()
try:
    companies = central.query(CompanyRegistryORM).all()
    if not companies:
        print("Aucune entreprise enregistrée dans le registre central.")
    for company in companies:
        url = get_tenant_database_url(company.tenant_id)
        tenant_engine = create_engine(url)
        ClientORM.__table__.create(tenant_engine, checkfirst=True)
        print(f"Table 'clients' vérifiée/crée pour {company.tenant_id} ({company.company_name})")
finally:
    central.close()

print("✅ Migration terminée.")
