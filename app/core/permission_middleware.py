from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.core.rbac import canonical_user_type

MODULE_BY_PREFIX = (
    ("/products", "stocks"),
    ("/warehouses", "stocks"),
    ("/clients", "crm"),
    ("/invoices", "facturation"),
    ("/purchases", "achats"),
    ("/treasury", "tresorerie"),
    ("/documents", "documents"),
    ("/ocr", "documents"),
    ("/idp", "documents"),
    ("/ai", "facturation"),  # l'assistant expose le chiffre d'affaires
    ("/company", "rh"),
    ("/users", "rh"),
    ("/admin/backups", "documents"),
    ("/audit", "rh"),
)


class ModulePermissionMiddleware(BaseHTTPMiddleware):
    """Applique le rôle de l'entreprise avant d'exécuter l'API du module."""

    async def dispatch(self, request, call_next):
        if request.method in {"OPTIONS", "HEAD"}:
            return await call_next(request)
        module = _module(request.url.path)
        if not module:
            return await call_next(request)
        authorization = request.headers.get("authorization", "")
        if not authorization.lower().startswith("bearer "):
            return await call_next(request)
        try:
            _enforce(authorization.split(None, 1)[1], module, _action(request.method, request.url.path), request.url.path)
        except PermissionError as exc:
            return JSONResponse(status_code=403, content={"detail": str(exc)})
        return await call_next(request)


def _module(path: str):
    for prefix, module in MODULE_BY_PREFIX:
        if path == prefix or path.startswith(prefix + "/"):
            return module
    return None


def _action(method: str, path: str) -> str:
    """Droit exigé par l'opération : chaque action a sa propre permission."""
    if method == "GET" or path.startswith("/ai"):
        return "can_read"
    if method == "DELETE":
        return "can_delete"
    if method in {"PUT", "PATCH"}:
        return "can_update"
    if path.rstrip("/").rsplit("/", 1)[-1] in {"confirm", "receive", "cancel", "validate"}:
        return "can_validate"
    return "can_create"


def readable_modules(db, user) -> set | None:
    """Modules consultables par ce compte. None = tous (administrateur)."""
    if canonical_user_type(user.user_type) in {"admin", "super_admin"}:
        return None
    return {row.module_name for row in _permissions(db, user) if row.can_read}


def _permissions(db, user) -> list:
    from app.models.rbac import PermissionORM, RoleORM

    role_id = user.role_id
    if not role_id and canonical_user_type(user.user_type) == "staff":
        # Sans rôle attribué : droits minimaux du collaborateur standard, jamais un accès complet.
        role = db.query(RoleORM).filter_by(tenant_id=user.tenant_id, name="Collaborateur Standard").first()
        role_id = role.id if role else None
    return db.query(PermissionORM).filter_by(role_id=role_id).all() if role_id else []


def _enforce(token: str, module: str, action: str, path: str) -> None:
    from jose import JWTError, jwt

    from app.core.config import ALGORITHM, SECRET_KEY
    from app.core.tenant_db import get_tenant_sessionmaker
    from app.models.user import UserORM

    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        return
    if payload.get("actor") == "super_admin":
        return
    tenant_id = payload.get("tenant_id")
    email = str(payload.get("sub") or "").strip().lower()
    if not tenant_id or not email:
        return
    db = get_tenant_sessionmaker(tenant_id)()
    try:
        user = db.query(UserORM).filter(UserORM.email == email, UserORM.tenant_id == tenant_id).first()
        if not user or canonical_user_type(user.user_type) in {"admin", "super_admin"}:
            return
        allowed = any(row.module_name == module and getattr(row, action) for row in _permissions(db, user))
        if canonical_user_type(user.user_type) == "external" and path.startswith("/ai"):
            allowed = False
        if not allowed:
            raise PermissionError(f"Le rôle de ce compte n'autorise pas cette opération sur le module « {module} ».")
    finally:
        db.close()
