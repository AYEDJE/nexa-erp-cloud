from contextlib import asynccontextmanager
import logging

from fastapi import Depends, FastAPI
from starlette.middleware.cors import CORSMiddleware

from app.api import (
    ai,
    clients,
    idp,
    invoices,
    meetings,
    products,
    purchases,
    rooms,
    security_trace,
    treasury,
    users,
    warehouse,
)
from app.api.audit import router as audit_router
from app.api.backups import router as backups_router
from app.api.company import router as company_router
from app.api.documents import router as documents_router
from app.api.ocr import router as ocr_router
from app.api.search import router as search_router
from app.api.security_admin import router as security_admin_router
from app.core.activity_middleware import ActivityTraceMiddleware
from app.core.config import get_cors_origins
from app.core.database import ensure_central_schema
from app.core.middleware import SecurityHeadersMiddleware
from app.core.permission_middleware import ModulePermissionMiddleware
from app.core.rbac import RoleChecker
from app.core.tenant import get_current_tenant_id
from app.core.tenant_db import tenant_database_name
from app.routers import auth, saas_auth, saas_platform
from app.services.saas_platform_service import ensure_platform_defaults

# Import all ERP & central models so metadata is complete for provisioning.
import app.models.activity  # noqa: F401
import app.models.audit  # noqa: F401
import app.models.meeting  # noqa: F401
import app.models.room  # noqa: F401
import app.models.tenant_registry  # noqa: F401
from app.models.client import ClientORM  # noqa: F401
from app.models.company import CompanyORM  # noqa: F401
from app.models.invoice import InvoiceItemORM, InvoiceORM  # noqa: F401
from app.models.product import ProductORM  # noqa: F401
from app.models.purchase import PurchaseOrderLineORM, PurchaseOrderORM, SupplierORM  # noqa: F401
from app.models.rbac import PermissionORM, RoleORM  # noqa: F401
from app.models.security import SecurityAlertORM, UserDeviceORM, UserSessionORM  # noqa: F401
from app.models.treasury import CashAccountORM, CashMovementORM  # noqa: F401
from app.models.user import UserORM  # noqa: F401
from app.models.warehouse import StockMovementORM, WarehouseORM  # noqa: F401

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        ensure_central_schema()
        ensure_platform_defaults()
    except Exception as exc:
        logger.exception("Erreur lors de l'initialisation de la base centrale : %s", exc)
    yield


app = FastAPI(
    title="NexaERP Cloud API",
    description="SaaS multi-entreprises : registre central et base ERP isolée par entreprise",
    version="2.7.0",
    lifespan=lifespan,
)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(ActivityTraceMiddleware)
app.add_middleware(ModulePermissionMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register central SaaS auth endpoints before secondary auth routes.
app.include_router(saas_platform.router)
app.include_router(saas_auth.router)
app.include_router(auth.router)
app.include_router(products.router)
app.include_router(clients.router)
app.include_router(users.router)
app.include_router(invoices.router)
app.include_router(warehouse.router)
app.include_router(purchases.router)
app.include_router(treasury.router)
app.include_router(security_trace.router)
app.include_router(documents_router)
app.include_router(ocr_router)
app.include_router(search_router)
app.include_router(ai.router)
app.include_router(audit_router)
app.include_router(security_admin_router)
app.include_router(backups_router)
app.include_router(company_router)
app.include_router(idp.router)
app.include_router(meetings.router)
app.include_router(rooms.router)
allow_admin_only = RoleChecker(["admin", "super_admin"])


@app.get("/")
def read_root():
    return {
        "status": "online",
        "app": "NexaERP Cloud API",
        "version": "2.7.0",
        "security": "Central registry and tenant-isolated databases",
    }


@app.get("/health")
def health_check():
    from datetime import datetime
    return {"status": "ok", "timestamp": datetime.utcnow().isoformat()}


@app.get("/whoami")
def whoami(tenant_id: str = Depends(get_current_tenant_id)):
    return {
        "message": f"Vous appartenez à l'entreprise : {tenant_id}",
        "tenant_id": tenant_id,
        "database_name": tenant_database_name(tenant_id),
        "workspace": "entreprise",
    }


@app.get("/admin/dashboard", dependencies=[Depends(allow_admin_only)])
def admin_dashboard():
    return {"message": "Accès autorisé : Panneau d'administration NexaERP Cloud."}
