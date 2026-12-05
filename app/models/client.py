from sqlalchemy import Column, String, Integer, Boolean
from pydantic import BaseModel
from app.core.database import Base

# --- Modèle SQLAlchemy (Base de données) ---
class ClientORM(Base):
    __tablename__ = "clients"

id = Column(Integer, primary_key=True, index=True, autoincrement=True)
tenant_id = Column(String, index=True, nullable=False)
code = Column(String, nullable=False)          # CLI-001, CLI-002...
name = Column(String, nullable=False)
type = Column(String, default="B2B")           # "B2B" ou "B2C"
tax_id = Column(String, nullable=True)         # Matricule fiscal
email = Column(String, nullable=True)
phone = Column(String, nullable=True)
city = Column(String, nullable=True)
address = Column(String, nullable=True)
portal_active = Column(Boolean, default=False)

# --- Schémas Pydantic ---
class ClientBase(BaseModel):
    code: str
    name: str
    type: str = "B2B"
    tax_id: str | None = None
    email: str | None = None
    phone: str | None = None
    city: str | None = None
    address: str | None = None
    portal_active: bool = False

class ClientCreate(ClientBase):
    pass

class ClientUpdate(BaseModel):
    name: str | None = None
    type: str | None = None
    tax_id: str | None = None
    email: str | None = None
    phone: str | None = None
    city: str | None = None
    address: str | None = None
    portal_active: bool | None = None

class ClientResponse(ClientBase):
    id: int
    tenant_id: str

class Config:
        from_attributes = True
