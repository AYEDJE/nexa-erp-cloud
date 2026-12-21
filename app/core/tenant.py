from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt

from app.core.config import ALGORITHM, SECRET_KEY
from app.core.database import CentralSessionLocal
from app.core.tenant_db import normalize_tenant_id
from app.models.tenant_registry import CompanyRegistryORM

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/login", auto_error=False)


def get_tenant_id(
    request: Request,
    token: str = Depends(oauth2_scheme),
    x_admin_access_reason: str | None = Header(default=None, alias="X-Admin-Access-Reason"),
) -> str:
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Jeton d'accès requis.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Jeton invalide ou expiré.",
        ) from exc

    from app.services.session_guard import assert_active_session
    assert_active_session(payload)

    tenant_id = payload.get("tenant_id")
    if not tenant_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tenant absent du jeton.",
        )
    tenant_id = normalize_tenant_id(tenant_id)

    # Encadrement strict des accès exceptionnels Super Admin aux données d'une entreprise
    if payload.get("actor") == "super_admin":
        reason = (x_admin_access_reason or "").strip()
        if len(reason) < 10:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Accès Super Admin aux données entreprise interdit sans justification explicite (en-tête X-Admin-Access-Reason, min. 10 caractères).",
            )
        from app.models.security import SecurityAlertORM
        from app.core.tenant_db import get_tenant_sessionmaker

        tdb = get_tenant_sessionmaker(tenant_id)()
        try:
            tdb.add(SecurityAlertORM(
                tenant_id=tenant_id,
                user_id=None,
                alert_type="super_admin_data_access",
                severity="high",
                ip_address=request.client.host if request.client else "unknown",
                details=f"Accès exceptionnel Super Admin ({payload.get('sub', 'inconnu')}) sur {request.method} {request.url.path} | Motif : {reason}",
            ))
            tdb.commit()
        finally:
            tdb.close()

    central = CentralSessionLocal()
    try:
        company = central.query(CompanyRegistryORM).filter_by(
            tenant_id=tenant_id, status="active"
        ).first()
        if not company:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Entreprise inactive ou inconnue.",
            )
    finally:
        central.close()
    return tenant_id


get_current_tenant_id = get_tenant_id
get_tenant = get_tenant_id
get_current_tenant = get_tenant_id