from typing import List
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.tenant import get_current_tenant_id
from app.core.rbac import RoleChecker
from app.models.client import ClientORM, ClientCreate, ClientUpdate, ClientResponse

router = APIRouter(prefix="/clients", tags=["Clients"])

allow_staff_or_admin = RoleChecker(["staff", "admin", "super_admin"])
allow_admin_only = RoleChecker(["admin", "super_admin"])


@router.post("/", response_model=ClientResponse, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(allow_staff_or_admin)])
def create_client(
    client_in: ClientCreate,
    tenant_id: str = Depends(get_current_tenant_id),
    db: Session = Depends(get_db)
):
    """Crée un client lié au tenant de l'utilisateur connecté."""
    existing = db.query(ClientORM).filter(
        ClientORM.tenant_id == tenant_id,
        ClientORM.code == client_in.code
    ).first()
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=f"Le code client {client_in.code} existe déjà.")

    new_client = ClientORM(tenant_id=tenant_id, **client_in.model_dump())
    db.add(new_client)
    db.commit()
    db.refresh(new_client)
    return new_client


@router.get("/", response_model=List[ClientResponse], dependencies=[Depends(allow_staff_or_admin)])
def list_clients(
    tenant_id: str = Depends(get_current_tenant_id),
    db: Session = Depends(get_db)
):
    """Liste UNIQUEMENT les clients appartenant au tenant de l'utilisateur."""
    return db.query(ClientORM).filter(ClientORM.tenant_id == tenant_id).all()


@router.put("/{client_id}", response_model=ClientResponse, dependencies=[Depends(allow_staff_or_admin)])
def update_client(
    client_id: int,
    client_in: ClientUpdate,
    tenant_id: str = Depends(get_current_tenant_id),
    db: Session = Depends(get_db)
):
    """Met à jour un client du tenant connecté."""
    client = db.query(ClientORM).filter(
        ClientORM.id == client_id, ClientORM.tenant_id == tenant_id
    ).first()
    if not client:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client introuvable.")

    for field, value in client_in.model_dump(exclude_unset=True).items():
        setattr(client, field, value)
    db.commit()
    db.refresh(client)
    return client


@router.delete("/{client_id}", status_code=status.HTTP_204_NO_CONTENT,
               dependencies=[Depends(allow_admin_only)])
def delete_client(
    client_id: int,
    tenant_id: str = Depends(get_current_tenant_id),
    db: Session = Depends(get_db)
):
    """Supprime un client (Réservé aux Admin). L'isolation empêche de toucher un autre tenant."""
    client = db.query(ClientORM).filter(
        ClientORM.id == client_id, ClientORM.tenant_id == tenant_id
    ).first()
    if not client:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client introuvable.")

    db.delete(client)
    db.commit()
    return None