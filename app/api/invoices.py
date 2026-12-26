from datetime import datetime
from typing import Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.rbac import canonical_user_type, get_current_user
from app.core.tenant import get_tenant_id
from app.models.invoice import InvoiceItemORM, InvoiceORM, InvoiceStatus
from app.schemas.invoice import InvoiceCreate, InvoiceResponse
from app.services.calculation_engine import calculate_invoice_totals
from app.services.pdf_service import generate_invoice_pdf
from app.services.treasury_service import collect_invoice
from app.utils.number_to_words import amount_to_words

router = APIRouter(prefix="/invoices", tags=["Invoices & Documents"])


def _visible_invoices(db: Session, tenant_id: str, current_user: dict):
    """Un compte du portail externe ne voit que les documents établis à son adresse e-mail."""
    query = db.query(InvoiceORM).filter(InvoiceORM.tenant_id == tenant_id)
    if canonical_user_type(current_user.get("user_type")) == "external":
        query = query.filter(func.lower(InvoiceORM.customer_email) == str(current_user.get("sub") or "").lower())
    return query


@router.post("/", response_model=InvoiceResponse, status_code=status.HTTP_201_CREATED)
def create_invoice(
    invoice_in: InvoiceCreate,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
):
    try:
        calc = calculate_invoice_totals([
            {
                "product_name": item.product_name,
                "image_url": item.image_url,
                "unit": item.unit,
                "quantity": item.quantity,
                "unit_price_ht": item.unit_price_ht,
                "tva_rate": item.tva_rate,
                "discount": item.discount,
            }
            for item in invoice_in.items
        ])
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )

    db_items = [
        InvoiceItemORM(
            product_name=line["product_name"],
            image_url=line["image_url"],
            unit=line["unit"],
            quantity=line["quantity"],
            unit_price_ht=line["unit_price_ht"],
            tva_rate=line["tva_rate"],
            discount=line["discount"],
            total_ht=float(line["total_ht"]),
            total_tva=float(line["total_tva"]),
            total_ttc=float(line["total_ttc"]),
        )
        for line in calc["lines"]
    ]

    total_ht = float(calc["total_ht"])
    tax_amount = float(calc["tax_amount"])
    total_ttc = float(calc["total_ttc"])

    date_str = datetime.utcnow().strftime("%Y%m%d")
    generated_number = f"{invoice_in.doc_type[:3]}-{date_str}-{str(uuid.uuid4())[:4].upper()}"

    words = amount_to_words(total_ttc, lang=invoice_in.language)

    issuer_dict = invoice_in.issuer.model_dump() if hasattr(invoice_in.issuer, "model_dump") else invoice_in.issuer.dict()
    customer_dict = invoice_in.customer.model_dump() if hasattr(invoice_in.customer, "model_dump") else invoice_in.customer.dict()
    bank_dict = None
    if invoice_in.bank_details:
        bank_dict = invoice_in.bank_details.model_dump() if hasattr(invoice_in.bank_details, "model_dump") else invoice_in.bank_details.dict()

    new_invoice = InvoiceORM(
        tenant_id=tenant_id,
        doc_type=invoice_in.doc_type,
        number=generated_number,
        customer_name=invoice_in.customer.name,
        customer_email=invoice_in.customer.email,
        issuer=issuer_dict,
        customer=customer_dict,
        bank_details=bank_dict,
        bc_number=invoice_in.bc_number,
        bc_date=invoice_in.bc_date,
        bl_number=invoice_in.bl_number,
        payment_terms=invoice_in.payment_terms,
        language=invoice_in.language,
        status=InvoiceStatus.DRAFT,
        total_ht=total_ht,
        tax_amount=tax_amount,
        total_ttc=total_ttc,
        total_in_words=words,
        items=db_items,
    )

    db.add(new_invoice)
    db.commit()
    db.refresh(new_invoice)
    return new_invoice


@router.get("/", response_model=list[InvoiceResponse])
def list_invoices(
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
    current_user: dict = Depends(get_current_user),
):
    return _visible_invoices(db, tenant_id, current_user).all()


@router.get("/{invoice_id}", response_model=InvoiceResponse)
def get_invoice_by_id(
    invoice_id: int,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
    current_user: dict = Depends(get_current_user),
):
    invoice = _visible_invoices(db, tenant_id, current_user).filter(InvoiceORM.id == invoice_id).first()

    if not invoice:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document introuvable pour ce tenant.",
        )
    return invoice


@router.get("/{invoice_id}/pdf")
def download_invoice_pdf(
    invoice_id: int,
    lang: Optional[str] = None,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
    current_user: dict = Depends(get_current_user),
):
    invoice = _visible_invoices(db, tenant_id, current_user).filter(InvoiceORM.id == invoice_id).first()

    if not invoice:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document introuvable pour ce tenant.",
        )

    selected_lang = lang or getattr(invoice, "language", "fr")
    pdf_bytes = generate_invoice_pdf(invoice, lang=selected_lang)
    filename = f"{invoice.number}_{selected_lang}.pdf"

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


class InvoicePaymentIn(BaseModel):
    method: str = "cash"
    amount: Optional[float] = Field(default=None, gt=0)
    paid_at: Optional[str] = None
    reference: Optional[str] = None
    account_id: Optional[int] = None


@router.post("/{invoice_id}/payments")
def record_invoice_payment(
    invoice_id: int,
    payment: InvoicePaymentIn,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
):
    """Encaissement d'une facture : alimente la caisse ou la banque de l'entreprise."""
    return collect_invoice(db, tenant_id, invoice_id, payment.model_dump())


@router.post("/{invoice_id}/online-payment")
def start_online_payment(invoice_id: int):
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="Le paiement en ligne n'est pas activé. Enregistrez un encaissement en espèces, virement, chèque ou mobile money.",
    )