from datetime import datetime, timedelta
import os
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy.orm import Session

from google.oauth2 import id_token as google_id_token
from google.auth.transport import requests as google_requests

from app.core.config import (
    FRONTEND_URL,
    GOOGLE_CLIENT_ID,
    LOCKOUT_DURATION_MINUTES,
    MAX_FAILED_LOGIN_ATTEMPTS,
    RESET_TOKEN_EXPIRE_MINUTES,
)
from app.core.database import CentralSessionLocal, get_central_db
from app.core.security import (
    compute_device_fingerprint,
    create_access_token,
    create_password_reset_token,
    create_refresh_token,
    create_temp_2fa_token,
    decode_jwt_token,
    get_client_ip,
    get_password_hash,
    is_password_reused,
    needs_password_rehash,
    normalize_email,
    parse_user_agent,
    password_reset_fingerprint,
    validate_password_policy,
    verify_captcha_token,
    verify_password,
)

from app.core.tenant_db import get_tenant_sessionmaker, normalize_tenant_id, tenant_database_name
from app.models.rbac import RoleORM
from app.models.tenant_registry import CompanyRegistryORM, TenantUserRegistryORM
from app.models.user import Token, UserCreate, UserORM, UserResponse, UserType
from app.models.security import PasswordHistoryORM, UserDeviceORM, UserSessionORM
from app.schemas.user import ForgotPasswordRequest, ResetPasswordRequest
from app.services.mailer import send_email
from app.services.saas_platform_service import ALLOWED_PLANS, record_login_event
from app.services.session_guard import (
    assert_ip_allowed,
    assert_ip_not_blocked,
    record_failed_login,
    reset_failed_logins,
)
from app.services.tenant_provisioning import provision_new_tenant

router = APIRouter(prefix="/auth", tags=["SaaS authentification"])


def _assert_workspace_is_free(central: Session, tenant_id: str) -> None:
    """Une inscription ne doit jamais ouvrir une base qui sert, ou a servi, à une autre entreprise.

    « a-b » et « a_b » donnent le même nom de base ; et une base peut survivre à la perte du registre
    central, auquel cas le nouvel inscrit deviendrait administrateur des anciennes données.
    """
    taken = central.query(CompanyRegistryORM).filter_by(database_name=tenant_database_name(tenant_id)).first()
    if taken is None:
        leftover = get_tenant_sessionmaker(tenant_id, allow_unregistered=True)()
        try:
            taken = leftover.query(UserORM.id).first()
        finally:
            leftover.close()
    if taken is not None:
        raise HTTPException(
            status_code=409,
            detail="Cet identifiant d'entreprise n'est pas disponible. Choisissez-en un autre.",
        )


def _workspace_payload(company: CompanyRegistryORM, user_type: str) -> dict:
    return {
        "tenant_id": company.tenant_id,
        "company_name": company.company_name,
        "database_name": company.database_name,
        "logical_database_name": company.logical_database_name,
        "environment_code": company.environment_code,
        "user_type": user_type,
        "workspace": "entreprise",
    }


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register_user(
    user_in: UserCreate,
    request: Request,
    central: Session = Depends(get_central_db),
):
    client_ip = get_client_ip(request)
    email = normalize_email(str(user_in.email))
    tenant_id = normalize_tenant_id(user_in.tenant_id)

    # --- 1. Vérification CAPTCHA backend (Google reCAPTCHA / hCaptcha) ---
    captcha_token = request.headers.get("X-Captcha-Token") or getattr(user_in, "captcha_token", None)
    captcha_provider = request.headers.get("X-Captcha-Provider") or getattr(user_in, "captcha_provider", "recaptcha")
    if captcha_token:
        ok, err_msg = await verify_captcha_token(captcha_provider, captcha_token, client_ip)
        if not ok:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err_msg)

    # --- 2. Politique avancée de mot de passe (Point 6) ---
    name_parts = (user_in.full_name or "").split()
    first_name = name_parts[0] if name_parts else None
    last_name = name_parts[-1] if len(name_parts) > 1 else None
    pwd_errors = validate_password_policy(
        user_in.password,
        email=email,
        first_name=first_name,
        last_name=last_name,
    )
    if pwd_errors:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Mot de passe non conforme à la politique de sécurité.", "errors": pwd_errors},
        )

    if user_in.user_type == UserType.SUPER_ADMIN:
        raise HTTPException(
            status_code=403,
            detail="Le super administrateur est un compte de la plateforme, pas un utilisateur d'entreprise.",
        )
    plan = (user_in.plan or "trial").strip().lower()
    if plan not in ALLOWED_PLANS:
        raise HTTPException(
            status_code=422,
            detail="Formule inconnue. Valeurs acceptées : trial, business, enterprise.",
        )
    if central.query(TenantUserRegistryORM).filter_by(email=email, tenant_id=tenant_id).first():
        raise HTTPException(status_code=400, detail="Cet utilisateur existe déjà dans cette entreprise.")

    company = central.query(CompanyRegistryORM).filter_by(tenant_id=tenant_id).first()
    if company is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"L'entreprise « {company.company_name} » existe déjà. "
                "Une nouvelle inscription ne rejoint pas une entreprise existante. "
                "Choisissez un autre nom, ou connectez-vous pour ajouter un collaborateur depuis l'espace de cette entreprise."
            ),
        )
    if user_in.user_type != UserType.ADMIN:
        raise HTTPException(
            status_code=422,
            detail="Le premier compte d'une entreprise doit être son administrateur.",
        )
    _assert_workspace_is_free(central, tenant_id)
    provision_new_tenant(
        tenant_id,
        company_name=user_in.company_name or tenant_id,
        plan=plan,
        legal_form=user_in.legal_form,
        tax_id=user_in.tax_id,
        activity=user_in.activity,
    )
    company = central.query(CompanyRegistryORM).filter_by(tenant_id=tenant_id).first()

    factory = get_tenant_sessionmaker(tenant_id)
    tenant_db = factory()
    try:
        existing = tenant_db.query(UserORM).filter(UserORM.email == email).first()
        if existing:
            raise HTTPException(
                status_code=400,
                detail="Un utilisateur avec cet e-mail existe déjà dans cette entreprise.",
            )
        hashed = get_password_hash(user_in.password)
        user = UserORM(
            tenant_id=tenant_id,
            email=email,
            full_name=user_in.full_name,
            hashed_password=hashed,
            user_type=user_in.user_type,
            is_active=True,
        )
        tenant_db.add(user)
        tenant_db.flush()

        # Enregistrement dans l'historique des mots de passe
        tenant_db.add(PasswordHistoryORM(
            tenant_id=tenant_id,
            user_id=user.id,
            password_hash=hashed,
        ))

        if user.user_type == UserType.ADMIN or str(getattr(user.user_type, "value", user.user_type)) == UserType.ADMIN.value:
            admin_role = (
                tenant_db.query(RoleORM)
                .filter_by(tenant_id=tenant_id, name="Administrateur d'entreprise")
                .first()
            )
            if admin_role:
                user.role_id = admin_role.id
        central.add(TenantUserRegistryORM(tenant_id=tenant_id, email=email, is_active=True))
        tenant_db.commit()
        central.commit()
        tenant_db.refresh(user)
        return user
    except Exception:
        tenant_db.rollback()
        central.rollback()
        raise
    finally:
        tenant_db.close()


@router.post("/login", response_model=Token)
def login_for_access_token(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    central: Session = Depends(get_central_db),
):
    client_ip = get_client_ip(request)
    assert_ip_allowed(client_ip)
    email = normalize_email(form_data.username)
    mappings = central.query(TenantUserRegistryORM).filter_by(email=email, is_active=True).all()
    requested_tenant = request.headers.get("X-Tenant-ID")
    if requested_tenant:
        requested_tenant = normalize_tenant_id(requested_tenant)
        mappings = [mapping for mapping in mappings if mapping.tenant_id == requested_tenant]
    if len(mappings) != 1:
        detail = (
            "Tenant requis: cet e-mail est associé à plusieurs entreprises."
            if mappings
            else "E-mail ou mot de passe incorrect."
        )
        record_login_event(email=email, success=False, ip_address=client_ip, detail="tenant_required" if mappings else "routing")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)

    tenant_id = mappings[0].tenant_id
    company = central.query(CompanyRegistryORM).filter_by(tenant_id=tenant_id, status="active").first()
    if not company:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="L'environnement de cette entreprise n'est pas actif.",
        )

    tenant_db = get_tenant_sessionmaker(tenant_id)()
    try:
        # --- Blocage IP temporaire : 5 tentatives / 5 minutes (Point 8) ---
        assert_ip_not_blocked(tenant_db, client_ip)

        user = (
            tenant_db.query(UserORM)
            .filter(UserORM.email == email, UserORM.tenant_id == tenant_id)
            .first()
        )
        if user and user.locked_until and user.locked_until > datetime.utcnow():
            remaining = int((user.locked_until - datetime.utcnow()).total_seconds() / 60) + 1
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "Compte temporairement verrouillé suite à plusieurs échecs. "
                    f"Réessayez dans {remaining} minute(s)."
                ),
            )
        if not user or not verify_password(form_data.password, user.hashed_password):
            blocked_secs = record_failed_login(
                tenant_db,
                tenant_id=tenant_id,
                ip_address=client_ip,
                email=email,
            )
            if user:
                from app.services.access_trace import record_connection

                user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
                if user.failed_login_attempts >= MAX_FAILED_LOGIN_ATTEMPTS:
                    user.locked_until = datetime.utcnow() + timedelta(minutes=LOCKOUT_DURATION_MINUTES)

                record_connection(
                    tenant_db,
                    user,
                    success=False,
                    ip_address=client_ip,
                    user_agent=request.headers.get("User-Agent", ""),
                    detail="mot de passe incorrect",
                )
                tenant_db.commit()
            record_login_event(
                email=email,
                tenant_id=tenant_id,
                success=False,
                ip_address=client_ip,
                detail="credentials",
            )
            if blocked_secs:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={
                        "message": "Trop de tentatives échouées. Adresse IP bloquée pendant 5 minutes.",
                        "retry_after_seconds": blocked_secs,
                    },
                    headers={"Retry-After": str(blocked_secs)},
                )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="E-mail ou mot de passe incorrect.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not user.is_active:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Compte utilisateur inactif.")

        # Connexion réussie : remise à zéro du compteur IP + migration transparente vers Argon2id
        reset_failed_logins(tenant_db, client_ip)
        if needs_password_rehash(user.hashed_password):
            new_hash = get_password_hash(form_data.password)
            user.hashed_password = new_hash
            tenant_db.add(PasswordHistoryORM(
                tenant_id=tenant_id,
                user_id=user.id,
                password_hash=new_hash,
            ))

        from app.core.rbac import canonical_user_type

        user_type = canonical_user_type(user.user_type)
        if user.is_two_factor_enabled:
            tenant_db.commit()
            temp_token = create_temp_2fa_token(
                {"sub": user.email, "tenant_id": tenant_id, "user_id": user.id, "user_type": user_type}
            )
            record_login_event(
                email=email,
                tenant_id=tenant_id,
                success=True,
                ip_address=client_ip,
                detail="2fa_challenge",
            )
            return {
                "requires_2fa": True,
                "temp_token": temp_token,
                "token_type": "bearer",
                **_workspace_payload(company, user_type),
            }

        user_agent = request.headers.get("User-Agent", "")
        ua = parse_user_agent(user_agent)
        device_fp = compute_device_fingerprint(client_ip, user_agent)
        device = (
            tenant_db.query(UserDeviceORM)
            .filter_by(user_id=user.id, device_identifier=device_fp)
            .first()
        )
        if device and device.status == "blocked":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cet appareil est bloqué.")
        if not device:
            tenant_db.add(
                UserDeviceORM(
                    tenant_id=tenant_id,
                    user_id=user.id,
                    device_identifier=device_fp,
                    device_name=ua["device"],
                    os=ua["os"],
                    browser=ua["browser"],
                    last_ip=client_ip,
                    status="authorized",
                )
            )
        else:
            device.last_seen = datetime.utcnow()
            device.last_ip = client_ip

        user.failed_login_attempts = 0
        user.locked_until = None
        refresh_token, jti, refresh_exp = create_refresh_token(
            {"sub": user.email, "tenant_id": tenant_id, "user_type": user_type, "user_id": user.id}
        )
        access_token = create_access_token(
            {"sub": user.email, "tenant_id": tenant_id, "user_type": user_type, "user_id": user.id, "jti": jti}
        )
        from app.services.session_guard import start_unique_session

        start_unique_session(
            tenant_db,
            tenant_id=tenant_id,
            user_id=user.id,
            jti=jti,
            device_id=device_fp,
            ip_address=client_ip,
            user_agent=user_agent,
            os_name=ua["os"],
            browser=ua["browser"],
            expires_at=refresh_exp,
        )
        from app.services.access_trace import dispatch_login_notifications, record_connection

        record_connection(
            tenant_db,
            user,
            success=True,
            ip_address=client_ip,
            user_agent=user_agent,
            detail="workspace",
        )
        tenant_db.commit()
        record_login_event(
            email=email,
            tenant_id=tenant_id,
            success=True,
            ip_address=client_ip,
            detail="workspace",
        )
        dispatch_login_notifications(tenant_id, user.id, client_ip)
        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "requires_2fa": False,
            **_workspace_payload(company, user_type),
        }
    finally:
        tenant_db.close()


# --- MOT DE PASSE OUBLIÉ / RÉINITIALISATION ---

@router.post("/forgot-password")
async def forgot_password(
    body: ForgotPasswordRequest,
    request: Request,
    central: Session = Depends(get_central_db),
):
    client_ip = get_client_ip(request)
    captcha_token = request.headers.get("X-Captcha-Token") or getattr(body, "captcha_token", None)
    captcha_provider = request.headers.get("X-Captcha-Provider") or getattr(body, "captcha_provider", "recaptcha")
    if captcha_token:
        ok, err_msg = await verify_captcha_token(captcha_provider, captcha_token, client_ip)
        if not ok:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err_msg)

    email = normalize_email(str(body.email))

    query = central.query(TenantUserRegistryORM).filter_by(email=email, is_active=True)
    if body.tenant_id:
        mappings = query.filter_by(tenant_id=normalize_tenant_id(body.tenant_id)).all()
    else:
        mappings = query.all()

    generic = {
        "message": "Si un compte existe pour cet e-mail, un lien de réinitialisation vient d'être envoyé."
    }
    if len(mappings) != 1:
        return generic

    tenant_id = mappings[0].tenant_id

    tenant_db = get_tenant_sessionmaker(tenant_id)()
    try:
        user = tenant_db.query(UserORM).filter_by(email=email, tenant_id=tenant_id).first()
    finally:
        tenant_db.close()

    if not user or not user.is_active:
        return generic

    token = create_password_reset_token({
        "sub": email,
        "tenant_id": tenant_id,
        "pwf": password_reset_fingerprint(user.hashed_password),
    })
    base = FRONTEND_URL
    link = f"{base}/reset-password.html?token={token}"

    mail_status, detail = send_email(
        email,
        "NexaERP — Réinitialisation de votre mot de passe",
        f"Bonjour,\n\nCliquez sur ce lien pour choisir un nouveau mot de passe (valable {RESET_TOKEN_EXPIRE_MINUTES} minutes) :\n{link}\n\n"
        "Si vous n'êtes pas à l'origine de cette demande, ignorez cet e-mail.",
    )
    print(f"[forgot-password] email={email} tenant={tenant_id} statut={mail_status} ({detail})")
    return generic


@router.post("/reset-password")
def reset_password(body: ResetPasswordRequest, central: Session = Depends(get_central_db)):
    payload = decode_jwt_token(body.token)
    if payload.get("token_type") != "reset_password":
        raise HTTPException(status_code=400, detail="Lien invalide ou expiré.")

    sub = payload.get("sub")
    tenant_id = payload.get("tenant_id")
    token_fingerprint = payload.get("pwf")
    if not sub or not tenant_id:
        raise HTTPException(status_code=400, detail="Lien invalide ou incomplet.")
    email = normalize_email(str(sub))

    company = central.query(CompanyRegistryORM).filter_by(tenant_id=tenant_id).first()
    if not company:
        raise HTTPException(status_code=400, detail="Lien invalide.")

    tenant_db = get_tenant_sessionmaker(tenant_id)()
    try:
        user = tenant_db.query(UserORM).filter_by(email=email, tenant_id=tenant_id).first()
        if not user:
            raise HTTPException(status_code=400, detail="Lien invalide.")

        if not token_fingerprint or token_fingerprint != password_reset_fingerprint(user.hashed_password):
            raise HTTPException(
                status_code=400,
                detail="Ce lien a déjà été utilisé. Demandez-en un nouveau.",
            )

        # Validation de la politique avancée de mot de passe
        name_parts = (user.full_name or "").split()
        pwd_errors = validate_password_policy(
            body.new_password,
            email=email,
            first_name=name_parts[0] if name_parts else None,
            last_name=name_parts[-1] if len(name_parts) > 1 else None,
        )
        if pwd_errors:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"message": "Nouveau mot de passe non conforme.", "errors": pwd_errors},
            )

        # Vérification de non-réutilisation (historique des anciens mots de passe)
        history_rows = (
            tenant_db.query(PasswordHistoryORM)
            .filter_by(tenant_id=tenant_id, user_id=user.id)
            .all()
        )
        old_hashes = [user.hashed_password] + [r.password_hash for r in history_rows]
        if is_password_reused(body.new_password, old_hashes):
            raise HTTPException(
                status_code=400,
                detail="Vous ne pouvez pas réutiliser un ancien mot de passe.",
            )

        new_hash = get_password_hash(body.new_password)
        user.hashed_password = new_hash
        user.failed_login_attempts = 0
        user.locked_until = None
        tenant_db.add(PasswordHistoryORM(
            tenant_id=tenant_id,
            user_id=user.id,
            password_hash=new_hash,
        ))
        tenant_db.query(UserSessionORM).filter_by(user_id=user.id, is_revoked=False).update(
            {"is_revoked": True}, synchronize_session=False
        )
        tenant_db.commit()
        return {"message": "Mot de passe modifié avec succès."}
    except HTTPException:
        tenant_db.rollback()
        raise
    except Exception:
        tenant_db.rollback()
        raise
    finally:
        tenant_db.close()


# --- CONNEXION AVEC GOOGLE ---

class GoogleLoginRequest(BaseModel):
    credential: str


@router.post("/google", response_model=Token)
def google_login(
    body: GoogleLoginRequest,
    request: Request,
    central: Session = Depends(get_central_db),
):
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(status_code=500, detail="Connexion Google non configurée côté serveur.")

    try:
        info = google_id_token.verify_oauth2_token(
            body.credential, google_requests.Request(), GOOGLE_CLIENT_ID
        )
    except ValueError:
        raise HTTPException(status_code=401, detail="Jeton Google invalide ou expiré.")

    if info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise HTTPException(status_code=401, detail="Émetteur du jeton invalide.")
    if not info.get("email_verified", False):
        raise HTTPException(status_code=401, detail="L'e-mail Google n'est pas vérifié.")

    email = normalize_email(info["email"])
    mappings = central.query(TenantUserRegistryORM).filter_by(email=email, is_active=True).all()

    if len(mappings) != 1:
        raise HTTPException(
            status_code=404,
            detail=(
                "Aucun compte NexaERP n'est associé à cet e-mail Google. "
                "Créez d'abord votre espace entreprise avec cet e-mail, "
                "puis la connexion Google fonctionnera."
            ),
        )

    tenant_id = mappings[0].tenant_id
    company = central.query(CompanyRegistryORM).filter_by(tenant_id=tenant_id, status="active").first()
    if not company:
        raise HTTPException(
            status_code=403,
            detail="L'environnement de cette entreprise n'est pas actif.",
        )

    tenant_db = get_tenant_sessionmaker(tenant_id)()
    try:
        user = tenant_db.query(UserORM).filter_by(email=email, tenant_id=tenant_id).first()
        if not user or not user.is_active:
            raise HTTPException(
                status_code=403,
                detail="Compte utilisateur introuvable ou inactif.",
            )

        from app.core.rbac import canonical_user_type

        user_type = canonical_user_type(user.user_type)
        if user.is_two_factor_enabled:
            temp_token = create_temp_2fa_token(
                {"sub": user.email, "tenant_id": tenant_id, "user_id": user.id, "user_type": user_type}
            )
            return {
                "requires_2fa": True,
                "temp_token": temp_token,
                "token_type": "bearer",
                **_workspace_payload(company, user_type),
            }

        client_ip = get_client_ip(request)
        user_agent = request.headers.get("User-Agent", "")
        ua = parse_user_agent(user_agent)
        device_fp = compute_device_fingerprint(client_ip, user_agent)
        device = (
            tenant_db.query(UserDeviceORM)
            .filter_by(user_id=user.id, device_identifier=device_fp)
            .first()
        )
        if device and device.status == "blocked":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cet appareil est bloqué.")
        if not device:
            tenant_db.add(
                UserDeviceORM(
                    tenant_id=tenant_id,
                    user_id=user.id,
                    device_identifier=device_fp,
                    device_name=ua["device"],
                    os=ua["os"],
                    browser=ua["browser"],
                    last_ip=client_ip,
                    status="authorized",
                )
            )
        else:
            device.last_seen = datetime.utcnow()
            device.last_ip = client_ip

        user.failed_login_attempts = 0
        user.locked_until = None
        refresh_token, jti, refresh_exp = create_refresh_token(
            {"sub": user.email, "tenant_id": tenant_id, "user_type": user_type, "user_id": user.id}
        )
        access_token = create_access_token(
            {"sub": user.email, "tenant_id": tenant_id, "user_type": user_type, "user_id": user.id, "jti": jti}
        )
        from app.services.session_guard import start_unique_session

        start_unique_session(
            tenant_db,
            tenant_id=tenant_id,
            user_id=user.id,
            jti=jti,
            device_id=device_fp,
            ip_address=client_ip,
            user_agent=user_agent,
            os_name=ua["os"],
            browser=ua["browser"],
            expires_at=refresh_exp,
        )
        from app.services.access_trace import record_connection

        record_connection(
            tenant_db,
            user,
            success=True,
            ip_address=client_ip,
            user_agent=user_agent,
            detail="google",
        )
        tenant_db.commit()

        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "requires_2fa": False,
            **_workspace_payload(company, user_type),
        }
    finally:
        tenant_db.close()