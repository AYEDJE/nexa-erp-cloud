"""Une seule session active par utilisateur, avec fermeture après inactivité."""
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.security import SecurityAlertORM, UserSessionORM


def idle_minutes() -> int:
    try:
        return max(0, int(os.getenv("SESSION_IDLE_MINUTES", "30")))
    except ValueError:
        return 30


def _naive(value):
    if value is None:
        return None
    if getattr(value, "tzinfo", None):
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def start_unique_session(db: Session, *, tenant_id: str, user_id: int, jti: str, device_id: str, ip_address: str, user_agent: str, os_name: str, browser: str, expires_at) -> int:
    """Ferme les sessions encore ouvertes, puis enregistre la nouvelle comme seule session autorisée."""
    now = datetime.utcnow()
    previous = db.query(UserSessionORM).filter(
        UserSessionORM.tenant_id == tenant_id,
        UserSessionORM.user_id == user_id,
        UserSessionORM.is_revoked == False,
    ).all()
    previous_ip = None
    for session in previous:
        session.is_revoked = True
        previous_ip = session.ip_address
    db.add(UserSessionORM(
        tenant_id=tenant_id,
        user_id=user_id,
        session_token=jti,
        device_id=device_id,
        ip_address=ip_address,
        user_agent=(user_agent or "")[:500] or None,
        os=os_name,
        browser=browser,
        is_revoked=False,
        created_at=now,
        last_active_at=now,
        expires_at=_naive(expires_at) or (now + timedelta(days=30)),
    ))
    if previous:
        db.add(SecurityAlertORM(
            tenant_id=tenant_id,
            user_id=user_id,
            alert_type="session_replaced",
            severity="medium",
            ip_address=ip_address,
            details="La nouvelle connexion a fermé la session précédente.",
        ))
    if previous_ip and ip_address and previous_ip != ip_address:
        db.add(SecurityAlertORM(
            tenant_id=tenant_id,
            user_id=user_id,
            alert_type="suspicious_login",
            severity="medium",
            ip_address=ip_address,
            details=f"Connexion depuis une adresse différente ({previous_ip} puis {ip_address}).",
        ))
    return len(previous)


def assert_active_session(payload: dict) -> None:
    if payload.get("actor") == "super_admin":
        return
    if payload.get("token_type") not in (None, "access", "refresh"):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Jeton inutilisable pour cette opération. Reconnectez-vous.")
    tenant_id = payload.get("tenant_id")
    jti = payload.get("jti")
    if not tenant_id or not jti:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session absente du jeton. Reconnectez-vous.")

    from app.core.tenant_db import get_tenant_sessionmaker

    db = get_tenant_sessionmaker(tenant_id)()
    try:
        session = db.query(UserSessionORM).filter(
            UserSessionORM.tenant_id == tenant_id,
            UserSessionORM.session_token == jti,
        ).first()
        if not session or session.is_revoked:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Cette session a été fermée par une nouvelle connexion.",
            )
        # Le compte fait foi, pas le jeton : désactivation et changement de rôle sont immédiats.
        from app.core.rbac import canonical_user_type
        from app.models.user import UserORM

        user = db.query(UserORM).filter(UserORM.id == session.user_id, UserORM.tenant_id == tenant_id).first()
        if not user or user.is_active is False:
            session.is_revoked = True
            db.commit()
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Compte désactivé ou introuvable.")
        payload["user_type"] = canonical_user_type(user.user_type)
        now = datetime.utcnow()
        expires = _naive(session.expires_at)
        if expires and expires < now:
            session.is_revoked = True
            db.commit()
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expirée. Reconnectez-vous.")
        last = _naive(session.last_active_at) or _naive(session.created_at) or now
        limit = idle_minutes()
        if limit and (now - last).total_seconds() > limit * 60:
            session.is_revoked = True
            db.add(SecurityAlertORM(
                tenant_id=tenant_id,
                user_id=session.user_id,
                alert_type="idle_timeout",
                severity="low",
                ip_address=session.ip_address,
                details=f"Session fermée après {limit} minutes sans activité.",
            ))
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Session fermée après {limit} minutes d'inactivité. Reconnectez-vous.",
            )
        if (now - last).total_seconds() >= 60:
            session.last_active_at = now
            db.commit()
    except HTTPException:
        raise
    finally:
        db.close()

# --- PROTECTION ANTI-FORCE BRUTE : 5 tentatives / 5 minutes (Point 8) ---
MAX_FAILED_ATTEMPTS = 5
BLOCK_DURATION_MINUTES = 5


def assert_ip_allowed(ip_address: str) -> None:
    """Blocage par IP commun à toute la plateforme : e-mails inconnus, toutes entreprises, Super Admin et 2FA.

    S'appuie sur le journal central. Une connexion complète n'efface que les échecs du même e-mail.
    """
    from app.core.database import CentralSessionLocal
    from app.models.tenant_registry import SaasLoginEventORM

    now = datetime.utcnow()
    window = timedelta(minutes=BLOCK_DURATION_MINUTES)
    db = CentralSessionLocal()
    try:
        events = (
            db.query(SaasLoginEventORM)
            .filter(SaasLoginEventORM.ip_address == ip_address, SaasLoginEventORM.created_at >= now - 2 * window)
            .order_by(SaasLoginEventORM.id.desc())
            .all()
        )
    finally:
        db.close()
    cleared, failures = set(), []
    for event in events:  # du plus récent au plus ancien
        if event.success:
            if event.detail != "2fa_challenge":
                cleared.add(event.email)
        elif event.email not in cleared and event.detail != "tenant_required":
            failures.append(_naive(event.created_at))
    if not failures:
        return
    latest = max(failures)
    if sum(1 for moment in failures if moment >= latest - window) < MAX_FAILED_ATTEMPTS:
        return
    remaining = int((latest + window - now).total_seconds())
    if remaining <= 0:
        return
    minutes, seconds = divmod(remaining, 60)
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail={
            "message": f"Trop de tentatives échouées. Réessayez dans {minutes} min {seconds:02d} s.",
            "retry_after_seconds": remaining,
        },
        headers={"Retry-After": str(max(1, remaining))},
    )


def assert_ip_not_blocked(db: Session, ip_address: str) -> None:
    """Lève une HTTP 429 avec compte à rebours si l'IP est temporairement bloquée."""
    from app.models.security import LoginAttemptORM

    now = datetime.utcnow()
    record = db.query(LoginAttemptORM).filter(
        LoginAttemptORM.ip_address == ip_address,
        LoginAttemptORM.email.is_(None),
    ).first()
    if not record or not record.blocked_until:
        return

    blocked_until = _naive(record.blocked_until)
    if blocked_until and blocked_until > now:
        remaining = int((blocked_until - now).total_seconds())
        mins, secs = divmod(max(1, remaining), 60)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "message": f"Trop de tentatives échouées. Adresse IP bloquée pendant {mins}m {secs:02d}s.",
                "retry_after_seconds": remaining,
                "blocked_until": blocked_until.isoformat() + "Z",
            },
            headers={"Retry-After": str(remaining)},
        )

    # Le blocage a expiré : levée automatique et réinitialisation
    record.blocked_until = None
    record.failed_count = 0
    record.first_failed_at = None
    db.commit()


def record_failed_login(db: Session, *, tenant_id: Optional[str], ip_address: str, email: Optional[str]) -> Optional[int]:
    """Incrémente le compteur d'échecs IP. Bloque 5 min au 5e échec.

    Retourne le nombre de secondes de blocage si déclenché, sinon None.
    """
    from app.models.security import LoginAttemptORM

    now = datetime.utcnow()
    record = db.query(LoginAttemptORM).filter(
        LoginAttemptORM.ip_address == ip_address,
        LoginAttemptORM.email.is_(None),
    ).first()

    if not record:
        record = LoginAttemptORM(
            ip_address=ip_address,
            email=None,
            failed_count=1,
            first_failed_at=now,
            last_attempt_at=now,
        )
        db.add(record)
    else:
        # Réinitialise la fenêtre si le dernier échec date de plus de 5 minutes
        first = _naive(record.first_failed_at)
        if first and (now - first).total_seconds() > BLOCK_DURATION_MINUTES * 60:
            record.failed_count = 1
            record.first_failed_at = now
        else:
            record.failed_count += 1
        record.last_attempt_at = now

    blocked_seconds = None
    if record.failed_count >= MAX_FAILED_ATTEMPTS:
        record.blocked_until = now + timedelta(minutes=BLOCK_DURATION_MINUTES)
        blocked_seconds = BLOCK_DURATION_MINUTES * 60
        db.add(SecurityAlertORM(
            tenant_id=tenant_id or "global",
            user_id=None,
            alert_type="brute_force",
            severity="high",
            ip_address=ip_address,
            details=f"IP bloquée {BLOCK_DURATION_MINUTES} min après {MAX_FAILED_ATTEMPTS} tentatives échouées (cible: {email or 'inconnue'}).",
        ))

    db.commit()
    return blocked_seconds


def reset_failed_logins(db: Session, ip_address: str) -> None:
    """Remet à zéro le compteur IP après une connexion réussie."""
    from app.models.security import LoginAttemptORM

    record = db.query(LoginAttemptORM).filter(
        LoginAttemptORM.ip_address == ip_address,
        LoginAttemptORM.email.is_(None),
    ).first()
    if record:
        record.failed_count = 0
        record.first_failed_at = None
        record.blocked_until = None
        record.last_attempt_at = datetime.utcnow()
        db.commit()