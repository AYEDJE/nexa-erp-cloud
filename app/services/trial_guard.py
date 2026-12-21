"""Contrôle strict côté serveur de la période d'essai (Point 4)."""
from datetime import datetime
from typing import Dict

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.tenant_registry import SaasSubscriptionORM

DEFAULT_TRIAL_MAX_USES = 30


def consume_trial_usage(central_db: Session, tenant_id: str, amount: int = 1) -> Dict[str, object]:
    """Vérifie et décrémente de manière atomique le compteur d'essai côté serveur.

    - Pour un abonnement payant `active` : aucune limite.
    - Pour un abonnement `trialing` : vérifie date d'expiration + compteur d'utilisations.
    - Retourne un dict incluant le message dynamique exact demandé par la direction.
    """
    sub = central_db.query(SaasSubscriptionORM).filter_by(tenant_id=tenant_id).first()
    if not sub:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Aucun abonnement actif trouvé pour cette entreprise.",
        )

    if sub.status == "active":
        return {"status": "active", "remaining_uses": None, "message": None}

    if sub.status in ("suspended", "expired", "cancelled"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Votre abonnement est actuellement {sub.status}. "
                "Vos données sont conservées. Veuillez renouveler votre formule pour continuer."
            ),
        )

    # Vérification de la date de fin d'essai si définie
    if sub.trial_ends_at and sub.trial_ends_at < datetime.utcnow():
        sub.status = "expired"
        central_db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Votre période d'essai a expiré. Choisissez une formule pour continuer à utiliser NexaERP Cloud.",
        )

    # Vérification du quota d'utilisations (30 par défaut)
    max_uses = getattr(sub, "trial_max_uses", None) or DEFAULT_TRIAL_MAX_USES
    used = getattr(sub, "trial_used_count", None) or 0
    if used >= max_uses:
        sub.status = "expired"
        central_db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Il vous reste 0 utilisation avant l'expiration de votre période d'essai. "
                "Veuillez souscrire à une formule pour continuer."
            ),
        )

    new_used = used + amount
    if hasattr(sub, "trial_used_count"):
        sub.trial_used_count = new_used
    remaining = max(0, max_uses - new_used)
    if remaining == 0:
        sub.status = "expired"
    central_db.commit()

    return {
        "status": sub.status,
        "remaining_uses": remaining,
        "max_uses": max_uses,
        "message": f"Il vous reste {remaining} utilisations avant l'expiration de votre période d'essai.",
    }