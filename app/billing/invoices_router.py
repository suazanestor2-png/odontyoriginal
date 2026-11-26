from datetime import date

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.billing import service
from app.billing.schemas import (
    InvoiceCreateIn,
    InvoiceOut,
    InvoiceSummaryOut,
    InvoiceVoidIn,
    PatientStatementOut,
    PaymentIn,
)
from app.billing.service import (
    get_invoice_for_actor,
    invoice_detail,
)
from app.core.database import get_db
from app.core.deps import require_permission
from app.identity.models import User

router = APIRouter(prefix="/invoices", tags=["Facturacion"])


@router.post("", response_model=InvoiceOut, status_code=status.HTTP_201_CREATED)
def create_invoice(
    data: InvoiceCreateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("billing.create")),
):
    return service.create_invoice(data, db, actor)


@router.get("", response_model=list[InvoiceSummaryOut])
def list_invoices(
    response: Response,
    patient_id: int | None = Query(None),
    status_filter: str | None = Query(None, alias="status", pattern=r"^(pendiente|parcial|pagada|anulada)$"),
    overdue: bool | None = Query(None, description="true = solo las vencidas con saldo"),
    from_date: date | None = Query(None, description="Fecha de emision desde"),
    to_date: date | None = Query(None, description="Fecha de emision hasta"),
    q: str | None = Query(None, max_length=50, description="Numero de factura o nombre/documento del paciente"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("billing.view")),
):
    items, total = service.list_invoices(patient_id, status_filter, overdue, from_date, to_date, q, limit, offset, db, actor)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/patients/{patient_id}/statement", response_model=PatientStatementOut)
def patient_statement(
    patient_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("billing.view")),
):
    """Estado de cuenta del paciente: lo facturado, lo pagado y lo que debe."""
    return service.patient_statement(patient_id, db, actor)


@router.get("/{invoice_id}", response_model=InvoiceOut)
def get_invoice(
    invoice_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("billing.view")),
):
    return invoice_detail(get_invoice_for_actor(db, invoice_id, actor))


@router.get("/{invoice_id}/pdf")
def get_invoice_pdf(
    invoice_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("billing.view")),
):
    pdf_bytes, nombre = service.invoice_pdf(db, actor, invoice_id)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{nombre}"'},
    )


@router.post("/{invoice_id}/payments", response_model=InvoiceOut, status_code=status.HTTP_201_CREATED)
def register_payment(
    invoice_id: int,
    data: PaymentIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("billing.create")),
):
    """Registra un pago total o un abono. Bloquea la factura para que dos pagos simultaneos no se pasen del total."""
    return service.register_payment(invoice_id, data, db, actor)


@router.post("/{invoice_id}/void", response_model=InvoiceOut)
def void_invoice(
    invoice_id: int,
    data: InvoiceVoidIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("billing.void")),
):
    """Anula una factura (no se borra). Solo si no tiene pagos registrados."""
    return service.void_invoice(invoice_id, data, db, actor)
