from datetime import date, timedelta

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.appointments.models import Appointment
from app.controls.models import PatientControl
from app.controls.schemas import ControlCreateIn, ControlOut, ControlUpdateIn
from app.core.dates import today_bogota  # noqa: F401  (se reexporta para los otros modulos)
from app.identity.audit import log_event
from app.identity.models import User
from app.patients.models import Patient

# Una cita "cubre" un control si cae desde 14 dias antes hasta 30 dias despues de su fecha.
# Antes de eso es otra consulta (por ejemplo, la misma cita en la que se dejo el control).
MARGEN_ANTES = timedelta(days=14)
MARGEN_DESPUES = timedelta(days=30)
ESTADOS_CITA_ACTIVOS = ("programada", "confirmada")


def find_covering_appointment(db: Session, control: PatientControl, desde: date | None = None) -> Appointment | None:
    """Primera cita activa del paciente cercana a la fecha del control (y no anterior a 'desde')."""
    inicio = control.due_date - MARGEN_ANTES
    if desde and desde > inicio:
        inicio = desde
    return db.scalar(
        select(Appointment)
        .where(
            Appointment.clinic_id == control.clinic_id,
            Appointment.patient_id == control.patient_id,
            Appointment.status.in_(ESTADOS_CITA_ACTIVOS),
            Appointment.scheduled_date >= inicio,
            Appointment.scheduled_date <= control.due_date + MARGEN_DESPUES,
        )
        .order_by(Appointment.scheduled_date, Appointment.start_time)
    )


def link_controls_to_appointment(db: Session, appt: Appointment) -> int:
    """Al crear una cita, marca como agendados los controles pendientes que esa cita cubre."""
    pendientes = db.scalars(
        select(PatientControl).where(
            PatientControl.clinic_id == appt.clinic_id,
            PatientControl.patient_id == appt.patient_id,
            PatientControl.status == "pendiente",
            PatientControl.due_date >= appt.scheduled_date - MARGEN_DESPUES,
            PatientControl.due_date <= appt.scheduled_date + MARGEN_ANTES,
        )
    ).all()
    for control in pendientes:
        control.status = "agendado"
        control.appointment_id = appt.id
    return len(pendientes)


def unlink_controls_from_appointment(db: Session, appt: Appointment) -> int:
    """Si se cancela la cita (o el paciente no asiste), sus controles vuelven a quedar pendientes."""
    controles = db.scalars(
        select(PatientControl).where(
            PatientControl.appointment_id == appt.id,
            PatientControl.status == "agendado",
        )
    ).all()
    for control in controles:
        control.status = "pendiente"
        control.appointment_id = None
    return len(controles)

def crear_control(
    db: Session,
    patient: Patient,
    due_date: date,
    reason: str,
    actor: User,
    clinical_entry_id: int | None = None,
) -> PatientControl:
    """Crea el control (sin commit). Si el paciente ya tiene una cita que lo cubre, queda agendado."""
    control = PatientControl(
        clinic_id=patient.clinic_id,
        patient_id=patient.id,
        due_date=due_date,
        reason=reason.strip(),
        status="pendiente",
        clinical_entry_id=clinical_entry_id,
        created_by=actor.id,
    )
    cita = find_covering_appointment(db, control, desde=today_bogota())
    if cita:
        control.status = "agendado"
        control.appointment_id = cita.id
    db.add(control)
    return control


def control_out(c: PatientControl) -> ControlOut:
    return ControlOut(
        id=c.id,
        patient_id=c.patient_id,
        patient_name=c.patient.full_name,
        patient_phone=c.patient.phone_number,
        due_date=c.due_date,
        days_left=(c.due_date - today_bogota()).days,
        reason=c.reason,
        status=c.status,
        appointment_id=c.appointment_id,
        clinical_entry_id=c.clinical_entry_id,
        created_at=c.created_at,
        created_by=c.created_by,
    )


def get_control_or_404(db: Session, control_id: int, actor: User) -> PatientControl:
    control = db.get(PatientControl, control_id)
    if not control or (actor.role.name != "super_admin" and control.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Control no encontrado")
    return control


def _validar_fecha_futura(due_date: date) -> None:
    if due_date <= today_bogota():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "La fecha del control debe ser posterior a hoy")


def create_control(data: ControlCreateIn, db: Session, actor: User):
    patient = db.get(Patient, data.patient_id)
    if not patient or (actor.role.name != "super_admin" and patient.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Paciente no encontrado")
    _validar_fecha_futura(data.due_date)

    control = crear_control(db, patient, data.due_date, data.reason, actor)
    db.commit()
    db.refresh(control)
    log_event(db, "CONTROL_CREATED", actor.id, f"control={control.id} patient={patient.id}")
    return control_out(control)


def list_controls(
    patient_id: int | None,
    status_filter: str | None,
    from_date: date | None,
    to_date: date | None,
    limit: int,
    offset: int,
    db: Session,
    actor: User,
):
    query = select(PatientControl)
    if actor.role.name != "super_admin":
        query = query.where(PatientControl.clinic_id == actor.clinic_id)
    if patient_id:
        query = query.where(PatientControl.patient_id == patient_id)
    if status_filter:
        query = query.where(PatientControl.status == status_filter)
    if from_date:
        query = query.where(PatientControl.due_date >= from_date)
    if to_date:
        query = query.where(PatientControl.due_date <= to_date)

    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    items = db.scalars(query.order_by(PatientControl.due_date, PatientControl.id).limit(limit).offset(offset)).all()

    return [control_out(c) for c in items], total


def update_control(control_id: int, data: ControlUpdateIn, db: Session, actor: User):
    control = get_control_or_404(db, control_id, actor)
    values = data.model_dump(exclude_unset=True)

    if "due_date" in values and values["due_date"] is not None and values["due_date"] != control.due_date:
        _validar_fecha_futura(values["due_date"])
        control.due_date = values["due_date"]
        # Fecha nueva: los avisos vuelven a empezar
        control.reminder_7d_sent = False
        control.reminder_3d_sent = False

    if values.get("reason"):
        control.reason = values["reason"].strip()

    if values.get("appointment_id") is not None:
        appt = db.get(Appointment, values["appointment_id"])
        if not appt or appt.clinic_id != control.clinic_id or appt.patient_id != control.patient_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "La cita no corresponde a este paciente")
        if appt.status == "cancelada":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "No se puede vincular una cita cancelada")
        control.appointment_id = appt.id
        control.status = "agendado"

    if values.get("status"):
        nuevo = values["status"]
        if nuevo == "agendado" and control.appointment_id is None and values.get("appointment_id") is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Para marcarlo como agendado envia appointment_id")
        if nuevo == "pendiente":
            control.appointment_id = None
        control.status = nuevo

    db.commit()
    db.refresh(control)
    log_event(db, "CONTROL_UPDATED", actor.id, f"control={control.id} status={control.status}")
    return control_out(control)
