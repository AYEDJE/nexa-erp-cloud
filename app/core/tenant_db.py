import hashlib
import os
import re
from typing import Dict

from fastapi import HTTPException, status
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.core.database import normalize_database_url

BASE_DATABASE_URL = normalize_database_url(os.getenv("DATABASE_URL", "sqlite:///./erp.db"))
tenant_session_factories: Dict[str, sessionmaker] = {}
_shared_pg_engine = None
_TENANT_ID_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9_-]{0,78}[a-z0-9])?$")


def normalize_tenant_id(tenant_id: str) -> str:
    value = (tenant_id or "").strip().lower().replace(" ", "-")
    if not _TENANT_ID_PATTERN.fullmatch(value):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Identifiant d'entreprise invalide.",
        )
    return value


def tenant_database_name(tenant_id: str) -> str:
    """Génère un nom de schéma/base unique et sans collision (limite PostgreSQL 63 octets)."""
    clean = normalize_tenant_id(tenant_id).replace("-", "_")
    base = f"nexa_tenant_{clean}"
    if len(base) <= 63:
        return base
    # Hash court déterministe pour éviter toute collision entre identifiants longs
    suffix = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:8]
    return f"{base[:54]}_{suffix}"


def evict_tenant_cache(tenant_id: str) -> None:
    """Supprime la factory en mémoire lors d'une suspension ou fermeture d'entreprise."""
    try:
        normalized = normalize_tenant_id(tenant_id)
    except HTTPException:
        return
    factory = tenant_session_factories.pop(normalized, None)
    if factory is not None and is_sqlite_backend():
        bind = factory.kw.get("bind")
        if bind is not None:
            bind.dispose()


def is_sqlite_backend() -> bool:
    return BASE_DATABASE_URL.startswith("sqlite")


def get_shared_postgres_engine():
    global _shared_pg_engine
    if _shared_pg_engine is None:
        _shared_pg_engine = create_engine(BASE_DATABASE_URL, pool_pre_ping=True)
    return _shared_pg_engine


def get_tenant_database_url(tenant_id: str) -> str:
    db_name = tenant_database_name(tenant_id)
    url = make_url(BASE_DATABASE_URL)
    if url.drivername.startswith("sqlite"):
        return str(url.set(database=f"{db_name}.db"))
    return BASE_DATABASE_URL


def ensure_postgres_tenant_schema(tenant_id: str) -> str:
    """Crée un schéma PostgreSQL isolé par entreprise dans la base unique."""
    schema_name = tenant_database_name(tenant_id)
    pg_engine = get_shared_postgres_engine()
    from app.core.database import Base

    with pg_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema_name}"'))
        Base.metadata.create_all(
            bind=conn.execution_options(schema_translate_map={None: schema_name})
        )
    return schema_name


def get_tenant_sessionmaker(tenant_id: str, allow_unregistered: bool = False):
    normalized = normalize_tenant_id(tenant_id)
    if not allow_unregistered:
        from app.core.database import CentralSessionLocal
        from app.models.tenant_registry import CompanyRegistryORM

        central = CentralSessionLocal()
        try:
            record = central.query(CompanyRegistryORM).filter_by(
                tenant_id=normalized, status="active"
            ).first()
            if not record:
                evict_tenant_cache(normalized)
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Entreprise inconnue ou inactive.",
                )
        finally:
            central.close()

    if normalized not in tenant_session_factories:
        try:
            if is_sqlite_backend():
                db_url = get_tenant_database_url(normalized)
                tenant_engine = create_engine(
                    db_url, connect_args={"check_same_thread": False}
                )
                from app.core.database import ensure_schema_up_to_date

                ensure_schema_up_to_date(tenant_engine)
                tenant_session_factories[normalized] = sessionmaker(
                    autocommit=False, autoflush=False, bind=tenant_engine
                )
            else:
                schema_name = ensure_postgres_tenant_schema(normalized)
                pg_engine = get_shared_postgres_engine().execution_options(
                    schema_translate_map={None: schema_name}
                )
                tenant_session_factories[normalized] = sessionmaker(
                    autocommit=False, autoflush=False, bind=pg_engine
                )
        except Exception as exc:
            raise HTTPException(
                status_code=500, detail="Impossible d'ouvrir la base de l'entreprise."
            ) from exc
    return tenant_session_factories[normalized]