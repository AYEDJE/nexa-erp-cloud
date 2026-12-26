import logging
from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from pydantic import BaseModel

from app.core.database import get_db
from app.core.tenant import get_current_tenant_id
from app.core.rbac import RoleChecker
from app.services.backup_service import (
    RestoreNeedsConfirmation,
    create_tenant_backup_snapshot,
    restore_tenant_from_snapshot
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin/backups", tags=["Sauvegardes & Restauration"])

allow_admin_only = RoleChecker(["admin", "super_admin"])


class RestoreRequest(BaseModel):
    snapshot: Dict[str, Any]
    # Valeur « confirm » renvoyée avec l'aperçu (409) : accord pour remplacer les données présentes.
    confirm: Optional[str] = None


@router.post("/export", dependencies=[Depends(allow_admin_only)])
def export_backup(
    tenant_id: str = Depends(get_current_tenant_id),
    current_user: dict = Depends(allow_admin_only),
    db: Session = Depends(get_db)
):
    """
    Exporte une sauvegarde complète des données du tenant (JSON), pièces jointes comprises.
    """
    snapshot = create_tenant_backup_snapshot(tenant_id=tenant_id, db=db, user_id=current_user.get("user_id"))
    return snapshot


@router.post("/restore", dependencies=[Depends(allow_admin_only)])
def restore_backup(
    request: RestoreRequest,
    tenant_id: str = Depends(get_current_tenant_id),
    current_user: dict = Depends(allow_admin_only),
    db: Session = Depends(get_db)
):
    """
    Restaure les données du tenant depuis un instantané avec validation d'intégrité.
    """
    try:
        result = restore_tenant_from_snapshot(
            snapshot=request.snapshot,
            target_tenant_id=tenant_id,
            db=db,
            user_id=current_user.get("user_id"),
            confirm=request.confirm,
        )
        return result
    except RestoreNeedsConfirmation as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "Cette restauration remplacerait des données présentes. Rien n'a été modifié.",
                "changes": e.changes,
                "confirm": e.confirm,
            },
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Échec de la restauration : {e}"
        )
    except Exception:
        logger.exception("Restauration interrompue")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="La restauration a été interrompue par une erreur du serveur."
        )
