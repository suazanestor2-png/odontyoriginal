from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.appointments.models import Appointment
from app.billing.models import BillingSettings, Expense, Invoice, InvoiceItem, Payment
from app.billing.pdf import render_invoice_pdf
from app.billing.schemas import (
    BillingSettingsUpdateIn,
    ExpenseCreateIn,
    ExpensePayIn,
    ExpenseVoidIn,
    InvoiceCreateIn,
    InvoiceItemOut,
    InvoiceOut,
    InvoiceSummaryOut,
    InvoiceVoidIn,
    PatientStatementOut,
    PaymentIn,
    PaymentOut,
)
from app.catalogs.models import CupsCode
from app.clinics.models import Clinic
from app.core.dates import today_bogota
from app.identity.audit import log_event
from app.identity.models import User
from app.patients.models import Patient

CERO = Decimal("0")


def get_or_create_settings(db: Session, clinic_id: int, lock: bool = False) -> BillingSettings:
    query = select(BillingSettings).where(BillingSettings.clinic_id == clinic_id)
    if lock:
        query = query.with_for_update()
    settings = db.scalar(query)
    if not settings:
        settings = BillingSettings(clinic_id=clinic_id, invoice_prefix="FAC", next_number=1, payment_terms_days=0)
        db.add(settings)
        db.flush()
        if lock:
            settings = db.scalar(query)
    return settings


def next_invoice_number(db: Session, clinic_id: int) -> tuple[int, str, BillingSettings]:
    """Reserva el siguiente consecutivo de la clinica (con bloqueo, para que dos cajas no repitan numero)."""
    settings = get_or_create_settings(db, clinic_id, lock=True)
    seq = settings.next_number
    settings.next_number = seq + 1
    return seq, f"{settings.invoice_prefix}-{seq:04d}", settings


def status_for(total: Decimal, paid: Decimal) -> str:
    if paid <= CERO and total > CERO:
        return "pendiente"
    if paid < total:
        return "parcial"
    return "pagada"


def is_overdue(invoice: Invoice, hoy: date | None = None) -> bool:
    hoy = hoy or today_bogota()
    return invoice.status in ("pendiente", "parcial") and invoice.due_date < hoy


def invoice_summary(invoice: Invoice) -> InvoiceSummaryOut:
    return InvoiceSummaryOut(
        id=invoice.id,
        number=invoice.number,
        patient_id=invoice.patient_id,
        patient_name=invoice.patient.full_name,
        appointment_id=invoice.appointment_id,
        issue_date=invoice.issue_date,
        due_date=invoice.due_date,
        status=invoice.status,
        total=invoice.total,
        paid_amount=invoice.paid_amount,
        balance=invoice.balance,
        is_overdue=is_overdue(invoice),
    )


def invoice_detail(invoice: Invoice) -> InvoiceOut:
    base = invoice_summary(invoice).model_dump()
    return InvoiceOut(
        **base,
        patient_document=f"{invoice.patient.document_type} {invoice.patient.document_number}",
        subtotal=invoice.subtotal,
        discount=invoice.discount,
        notes=invoice.notes,
        void_reason=invoice.void_reason,
        voided_at=invoice.voided_at,
        created_at=invoice.created_at,
        created_by=invoice.created_by,
        items=[InvoiceItemOut.model_validate(i) for i in invoice.items],
        payments=[PaymentOut.model_validate(p) for p in invoice.payments],
    )


def get_invoice_for_actor(db: Session, invoice_id: int, actor, lock: bool = False) -> Invoice:
    query = select(Invoice).where(Invoice.id == invoice_id)
    if lock:
        query = query.with_for_update()
    invoice = db.scalar(query)
    if not invoice or (actor.role.name != "super_admin" and invoice.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Factura no encontrada")
    return invoice


def default_due_date(settings: BillingSettings, issue_date: date) -> date:
    return issue_date + timedelta(days=settings.payment_terms_days or 0)


def _patient_of_clinic(db: Session, patient_id: int, actor: User) -> Patient:
    patient = db.get(Patient, patient_id)
    if not patient or (actor.role.name != "super_admin" and patient.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Paciente no encontrado")
    return patient


def create_invoice(data: InvoiceCreateIn, db: Session, actor: User):
    patient = _patient_of_clinic(db, data.patient_id, actor)

    if data.appointment_id is not None:
        appt = db.get(Appointment, data.appointment_id)
        if not appt or appt.clinic_id != patient.clinic_id or appt.patient_id != patient.id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "La cita no corresponde a este paciente")

    items: list[InvoiceItem] = []
    subtotal = CERO
    for item in data.items:
        description = item.description
        cups_code = None
        if item.cups_code:
            cups = db.get(CupsCode, item.cups_code.strip().upper())
            if not cups or not cups.is_active:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"El codigo CUPS {item.cups_code} no existe o no esta vigente")
            cups_code = cups.code
            description = description or cups.name[:300]
        line_total = item.unit_price * item.quantity
        subtotal += line_total
        items.append(InvoiceItem(
            description=description.strip(), cups_code=cups_code, quantity=item.quantity,
            unit_price=item.unit_price, line_total=line_total,
        ))

    if data.discount > subtotal:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "El descuento no puede ser mayor que el subtotal")
    total = subtotal - data.discount

    hoy = today_bogota()
    seq, number, settings = next_invoice_number(db, patient.clinic_id)
    due_date = data.due_date or default_due_date(settings, hoy)
    if due_date < hoy:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "La fecha de vencimiento no puede ser anterior a hoy")

    invoice = Invoice(
        clinic_id=patient.clinic_id,
        number_seq=seq,
        number=number,
        patient_id=patient.id,
        appointment_id=data.appointment_id,
        issue_date=hoy,
        due_date=due_date,
        subtotal=subtotal,
        discount=data.discount,
        total=total,
        paid_amount=CERO,
        status=status_for(total, CERO),
        notes=data.notes,
        created_by=actor.id,
        items=items,
    )
    db.add(invoice)
    db.commit()
    db.refresh(invoice)
    log_event(db, "INVOICE_CREATED", actor.id, f"invoice={invoice.id} number={invoice.number} total={invoice.total}")
    return invoice_detail(invoice)


def list_invoices(
    patient_id: int | None,
    status_filter: str | None,
    overdue: bool | None,
    from_date: date | None,
    to_date: date | None,
    q: str | None,
    limit: int,
    offset: int,
    db: Session,
    actor: User,
):
    query = select(Invoice).join(Patient, Invoice.patient_id == Patient.id)
    if actor.role.name != "super_admin":
        query = query.where(Invoice.clinic_id == actor.clinic_id)
    if patient_id:
        query = query.where(Invoice.patient_id == patient_id)
    if status_filter:
        query = query.where(Invoice.status == status_filter)
    if overdue:
        query = query.where(Invoice.status.in_(("pendiente", "parcial")), Invoice.due_date < today_bogota())
    if from_date:
        query = query.where(Invoice.issue_date >= from_date)
    if to_date:
        query = query.where(Invoice.issue_date <= to_date)
    if q:
        like = f"%{q.strip()}%"
        query = query.where(or_(Invoice.number.ilike(like), Patient.full_name.ilike(like), Patient.document_number.ilike(like)))

    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    items = db.scalars(query.order_by(Invoice.issue_date.desc(), Invoice.id.desc()).limit(limit).offset(offset)).all()
    return [invoice_summary(i) for i in items], total


def patient_statement(patient_id: int, db: Session, actor: User):
    """Estado de cuenta del paciente: lo facturado, lo pagado y lo que debe."""
    patient = _patient_of_clinic(db, patient_id, actor)
    invoices = db.scalars(
        select(Invoice).where(Invoice.patient_id == patient.id).order_by(Invoice.issue_date.desc(), Invoice.id.desc())
    ).all()
    validas = [i for i in invoices if i.status != "anulada"]
    return PatientStatementOut(
        patient_id=patient.id,
        patient_name=patient.full_name,
        total_invoiced=sum((i.total for i in validas), CERO),
        total_paid=sum((i.paid_amount for i in validas), CERO),
        balance=sum((i.balance for i in validas), CERO),
        open_invoices=sum(1 for i in validas if i.status in ("pendiente", "parcial")),
        invoices=[invoice_summary(i) for i in invoices],
    )


def register_payment(invoice_id: int, data: PaymentIn, db: Session, actor: User):
    """Registra un pago total o un abono. Bloquea la factura para que dos pagos simultaneos no se pasen del total."""
    invoice = get_invoice_for_actor(db, invoice_id, actor, lock=True)
    if invoice.status == "anulada":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No se pueden registrar pagos en una factura anulada")
    if invoice.status == "pagada":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "La factura ya esta pagada")

    saldo = invoice.total - invoice.paid_amount
    if data.amount > saldo:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"El pago supera el saldo pendiente ({saldo})")

    hoy = today_bogota()
    paid_on = data.paid_on or hoy
    if paid_on > hoy:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "La fecha del pago no puede ser futura")

    db.add(Payment(
        clinic_id=invoice.clinic_id, invoice_id=invoice.id, amount=data.amount, method=data.method,
        paid_on=paid_on, reference=data.reference, notes=data.notes, created_by=actor.id,
    ))
    invoice.paid_amount = invoice.paid_amount + data.amount
    invoice.status = status_for(invoice.total, invoice.paid_amount)
    db.commit()
    db.refresh(invoice)
    log_event(db, "PAYMENT_REGISTERED", actor.id,
              f"invoice={invoice.id} amount={data.amount} method={data.method} status={invoice.status}")
    return invoice_detail(invoice)


def void_invoice(invoice_id: int, data: InvoiceVoidIn, db: Session, actor: User):
    """Anula una factura (no se borra). Solo si no tiene pagos registrados."""
    invoice = get_invoice_for_actor(db, invoice_id, actor, lock=True)
    if invoice.status == "anulada":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "La factura ya esta anulada")
    if invoice.paid_amount > CERO:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "La factura tiene pagos registrados y no se puede anular",
        )

    invoice.status = "anulada"
    invoice.void_reason = data.reason.strip()
    invoice.voided_at = datetime.now(UTC).replace(tzinfo=None)
    invoice.voided_by = actor.id
    db.commit()
    db.refresh(invoice)
    log_event(db, "INVOICE_VOIDED", actor.id, f"invoice={invoice.id} number={invoice.number}")
    return invoice_detail(invoice)


def get_expense(db: Session, expense_id: int, actor: User) -> Expense:
    expense = db.get(Expense, expense_id)
    if not expense or (actor.role.name != "super_admin" and expense.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Gasto no encontrado")
    return expense


def create_expense(data: ExpenseCreateIn, db: Session, actor: User):
    if not actor.clinic_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Tu usuario no pertenece a ninguna clinica")
    hoy = today_bogota()
    if data.expense_date > hoy:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "La fecha del gasto no puede ser futura")

    expense = Expense(
        clinic_id=actor.clinic_id,
        expense_date=data.expense_date,
        category=data.category,
        description=data.description.strip(),
        supplier=data.supplier,
        supplier_invoice=data.supplier_invoice,
        amount=data.amount,
        due_date=data.due_date,
        created_by=actor.id,
    )
    if data.paid:
        if not data.payment_method:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Si el gasto ya esta pagado indica payment_method")
        expense.status = "pagado"
        expense.paid_on = data.paid_on or data.expense_date
        expense.payment_method = data.payment_method
        if expense.paid_on > hoy:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "La fecha de pago no puede ser futura")
    else:
        expense.status = "pendiente"

    db.add(expense)
    db.commit()
    db.refresh(expense)
    log_event(db, "EXPENSE_CREATED", actor.id, f"expense={expense.id} amount={expense.amount} status={expense.status}")
    return expense


def list_expenses(
    status_filter: str | None,
    category: str | None,
    from_date: date | None,
    to_date: date | None,
    limit: int,
    offset: int,
    db: Session,
    actor: User,
):
    query = select(Expense)
    if actor.role.name != "super_admin":
        query = query.where(Expense.clinic_id == actor.clinic_id)
    if status_filter:
        query = query.where(Expense.status == status_filter)
    if category:
        query = query.where(Expense.category == category)
    if from_date:
        query = query.where(Expense.expense_date >= from_date)
    if to_date:
        query = query.where(Expense.expense_date <= to_date)

    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    items = db.scalars(query.order_by(Expense.expense_date.desc(), Expense.id.desc()).limit(limit).offset(offset)).all()
    return items, total


def pay_expense(expense_id: int, data: ExpensePayIn, db: Session, actor: User):
    expense = get_expense(db, expense_id, actor)
    if expense.status != "pendiente":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Solo se puede pagar un gasto pendiente")
    paid_on = data.paid_on or today_bogota()
    if paid_on > today_bogota():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "La fecha de pago no puede ser futura")

    expense.status = "pagado"
    expense.paid_on = paid_on
    expense.payment_method = data.payment_method
    db.commit()
    db.refresh(expense)
    log_event(db, "EXPENSE_PAID", actor.id, f"expense={expense.id}")
    return expense


def void_expense(expense_id: int, data: ExpenseVoidIn, db: Session, actor: User):
    """Anula un gasto registrado por error (no se borra, queda en el historial)."""
    expense = get_expense(db, expense_id, actor)
    if expense.status == "anulado":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "El gasto ya esta anulado")
    expense.status = "anulado"
    expense.void_reason = data.reason.strip()
    db.commit()
    db.refresh(expense)
    log_event(db, "EXPENSE_VOIDED", actor.id, f"expense={expense.id}")
    return expense


def get_billing_settings(db: Session, actor: User):
    if not actor.clinic_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Tu usuario no pertenece a ninguna clinica")
    settings = get_or_create_settings(db, actor.clinic_id)
    db.commit()
    return settings


def update_billing_settings(data: BillingSettingsUpdateIn, db: Session, actor: User):
    if not actor.clinic_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Tu usuario no pertenece a ninguna clinica")
    settings = get_or_create_settings(db, actor.clinic_id, lock=True)
    values = data.model_dump(exclude_unset=True)

    if values.get("next_number") is not None:
        # No se puede bajar el consecutivo por debajo de una factura ya emitida
        maximo = db.scalar(select(func.max(Invoice.number_seq)).where(Invoice.clinic_id == actor.clinic_id)) or 0
        if values["next_number"] <= maximo:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"El consecutivo debe ser mayor que {maximo}")

    for field, value in values.items():
        if value is not None or field == "footer_text":
            setattr(settings, field, value)
    db.commit()
    db.refresh(settings)
    log_event(db, "BILLING_SETTINGS_UPDATED", actor.id, f"clinic={actor.clinic_id} campos={','.join(values)}")
    return settings


def invoice_pdf(db: Session, actor: User, invoice_id: int) -> tuple[bytes, str]:
    invoice = get_invoice_for_actor(db, invoice_id, actor)
    clinic = db.get(Clinic, invoice.clinic_id)
    settings = get_or_create_settings(db, invoice.clinic_id)
    pdf_bytes = render_invoice_pdf(invoice, clinic, settings)
    log_event(db, "INVOICE_PDF_DOWNLOADED", actor.id, f"invoice={invoice.id}")
    return pdf_bytes, f"{invoice.number}.pdf"
