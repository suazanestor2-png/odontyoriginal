"""Logica de negocio de la historia clinica: registrar consultas, listarlas y auditar accesos."""
from datetime import date

from fastapi import HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.appointments.models import Appointment
from app.appointments.service import validar_ventana_de_atencion
from app.catalogs.models import Cie10Code
from app.clinical_history.access import log_access
from app.clinical_history.models import ClinicalAccessLog, ClinicalEntry, ClinicalNote
from app.clinical_history.schemas import (
    AccessLogOut,
    ClarificationIn,
    ClarificationOut,
    ClinicalEntryCreateIn,
    ClinicalEntryOut,
)
from app.controls.models import PatientControl
from app.controls.service import crear_control, today_bogota
from app.core.dates import limites_utc
from app.identity.audit import log_event
from app.identity.models import User
from app.patients.models import Patient


def aclaraciones(db: Session, clinical_entry_id: int | None = None,
                 odontogram_entry_id: int | None = None) -> list[ClarificationOut]:
    query = select(ClinicalNote)
    if clinical_entry_id is not None:
        query = query.where(ClinicalNote.clinical_entry_id == clinical_entry_id)
    else:
        query = query.where(ClinicalNote.odontogram_entry_id == odontogram_entry_id)
    notas = db.scalars(query.order_by(ClinicalNote.created_at, ClinicalNote.id)).all()
    return [
        ClarificationOut(id=n.id, text=n.text, created_at=n.created_at, created_by=n.created_by,
                         created_by_name=n.author.full_name)
        for n in notas
    ]


def crear_aclaracion(db: Session, actor: User, registro, data: ClarificationIn, tipo: str) -> ClinicalNote:
    """Agrega una nota aclaratoria a una consulta o a un registro del odontograma (sin modificarlo)."""
    if actor.role.name == "odontologo" and registro.dentist_id != actor.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Solo puedes aclarar registros de tus propias citas")
    nota = ClinicalNote(
        clinic_id=registro.clinic_id,
        patient_id=registro.patient_id,
        clinical_entry_id=registro.id if tipo == "historia" else None,
        odontogram_entry_id=registro.id if tipo == "odontograma" else None,
        text=data.text.strip(),
        created_by=actor.id,
    )
    db.add(nota)
    db.commit()
    log_event(db, "CLINICAL_NOTE_ADDED", actor.id, f"{tipo}={registro.id} nota={nota.id}")
    return nota


# created_by apunta a users.id sin relacion declarada en el modelo (a proposito, para no
# repetir el patron de AmbiguousForeignKeysError que ya tuvimos con User/Role). Por eso
# el nombre de quien escribio la entrada se resuelve aqui con una consulta extra.
def to_out(e: ClinicalEntry, db: Session) -> ClinicalEntryOut:
    creator_name = None
    if e.created_by:
        creator = db.get(User, e.created_by)
        creator_name = creator.full_name if creator else None

    control = db.scalar(select(PatientControl).where(PatientControl.clinical_entry_id == e.id))

    return ClinicalEntryOut(
        id=e.id,
        patient_id=e.patient_id,
        patient_name=e.patient.full_name,
        appointment_id=e.appointment_id,
        dentist_id=e.dentist_id,
        dentist_name=e.dentist.full_name,
        antecedentes=e.antecedentes,
        motivo_consulta=e.motivo_consulta,
        examen=e.examen,
        diagnostico=e.diagnostico,
        diagnosis_code=e.diagnosis_code,
        diagnosis_name=e.diagnosis.name if e.diagnosis else None,
        tratamiento=e.tratamiento,
        created_at=e.created_at,
        created_by=e.created_by,
        created_by_name=creator_name,
        next_control_id=control.id if control else None,
        next_control_date=control.due_date if control else None,
        clarifications=aclaraciones(db, clinical_entry_id=e.id),
    )


def registrar_consulta(db: Session, actor: User, data: ClinicalEntryCreateIn) -> ClinicalEntryOut:
    appt = db.get(Appointment, data.appointment_id)
    if not appt or (actor.role.name != "super_admin" and appt.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cita no encontrada")

    if actor.role.name == "odontologo" and appt.dentist_id != actor.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Solo puedes registrar consultas de tus propias citas")

    if appt.status == "cancelada":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No se puede registrar una consulta para una cita cancelada")

    validar_ventana_de_atencion(appt)

    ya_existe = db.scalar(select(ClinicalEntry).where(ClinicalEntry.appointment_id == appt.id))
    if ya_existe:
        raise HTTPException(status.HTTP_409_CONFLICT, "Esta cita ya tiene una consulta registrada")

    codigo = data.diagnosis_code.strip().upper().replace(".", "")
    cie = db.get(Cie10Code, codigo)
    if not cie or not cie.is_active:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"diagnosis_code invalido o no vigente: {data.diagnosis_code}")

    if data.next_control_date and data.next_control_date <= today_bogota():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "La fecha del proximo control debe ser posterior a hoy")

    entry = ClinicalEntry(
        clinic_id=appt.clinic_id,
        patient_id=appt.patient_id,
        appointment_id=appt.id,
        dentist_id=appt.dentist_id,
        antecedentes=data.antecedentes,
        motivo_consulta=data.motivo_consulta,
        examen=data.examen,
        diagnostico=data.diagnostico,
        diagnosis_code=cie.code,
        tratamiento=data.tratamiento,
        created_by=actor.id,
    )
    db.add(entry)

    if appt.status != "atendida":
        appt.status = "atendida"

    if data.next_control_date:
        db.flush()  # necesitamos entry.id para vincular el control
        crear_control(
            db,
            appt.patient,
            data.next_control_date,
            data.next_control_reason or "Control",
            actor,
            clinical_entry_id=entry.id,
        )

    db.commit()
    db.refresh(entry)
    log_event(db, "CLINICAL_ENTRY_CREATED", actor.id, f"entry={entry.id} appointment={appt.id}")
    return to_out(entry, db)


def listar_historia(db: Session, request: Request, actor: User, patient_id: int, limit: int,
                    offset: int) -> tuple[list[ClinicalEntryOut], int]:
    patient = db.get(Patient, patient_id)
    if not patient or (actor.role.name != "super_admin" and patient.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Paciente no encontrado")

    query = select(ClinicalEntry).where(ClinicalEntry.patient_id == patient_id)
    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    items = db.scalars(query.order_by(ClinicalEntry.created_at.desc()).limit(limit).offset(offset)).all()

    log_access(db, request, actor, patient.clinic_id, patient.id, "historia.listar")
    return [to_out(e, db) for e in items], total


def registro_de_accesos(db: Session, actor: User, patient_id: int | None, user_id: int | None,
                        from_date: date | None, to_date: date | None, limit: int,
                        offset: int) -> tuple[list[AccessLogOut], int]:
    """Quien consulto la informacion clinica de los pacientes y cuando (solo admin)."""
    query = select(ClinicalAccessLog)
    if actor.role.name != "super_admin":
        query = query.where(ClinicalAccessLog.clinic_id == actor.clinic_id)
    if patient_id:
        query = query.where(ClinicalAccessLog.patient_id == patient_id)
    if user_id:
        query = query.where(ClinicalAccessLog.user_id == user_id)
    desde, hasta = limites_utc(from_date, to_date)  # accessed_at se guarda en UTC; las fechas son de Colombia
    if from_date:
        query = query.where(ClinicalAccessLog.accessed_at >= desde)
    if to_date:
        query = query.where(ClinicalAccessLog.accessed_at < hasta)

    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    items = db.scalars(query.order_by(ClinicalAccessLog.id.desc()).limit(limit).offset(offset)).all()
    return [
        AccessLogOut(
            id=a.id, patient_id=a.patient_id, patient_name=a.patient.full_name, user_id=a.user_id,
            user_name=a.user.full_name, user_role=a.user.role.name, action=a.action,
            resource_id=a.resource_id, ip_address=a.ip_address, accessed_at=a.accessed_at,
        )
        for a in items
    ], total


def ver_entrada(db: Session, request: Request, actor: User, entry_id: int) -> ClinicalEntryOut:
    entry = db.get(ClinicalEntry, entry_id)
    if not entry or (actor.role.name != "super_admin" and entry.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Entrada no encontrada")
    log_access(db, request, actor, entry.clinic_id, entry.patient_id, "historia.ver_entrada", entry.id)
    return to_out(entry, db)


def aclarar_consulta(db: Session, actor: User, entry_id: int, data: ClarificationIn) -> ClinicalEntryOut:
    entry = db.get(ClinicalEntry, entry_id)
    if not entry or (actor.role.name != "super_admin" and entry.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Entrada no encontrada")
    crear_aclaracion(db, actor, entry, data, "historia")
    db.refresh(entry)
    return to_out(entry, db)


def historia_pdf(db: Session, request: Request, actor: User, patient_id: int) -> tuple[bytes, str]:
    """Copia completa de la historia clinica en PDF: consultas, notas aclaratorias y odontograma."""
    from app.clinical_history.pdf import render_historia_pdf
    from app.clinics.models import Clinic
    from app.core.dates import now_bogota
    from app.odontogram import service as odontogram_service

    patient = db.get(Patient, patient_id)
    if not patient or (actor.role.name != "super_admin" and patient.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Paciente no encontrado")

    entradas = db.scalars(
        select(ClinicalEntry).where(ClinicalEntry.patient_id == patient_id).order_by(ClinicalEntry.created_at)
    ).all()
    consultas = [to_out(e, db) for e in entradas]
    odontograma = odontogram_service.odontograma_actual(db, request, actor, patient_id)
    log_access(db, request, actor, patient.clinic_id, patient.id, "historia.pdf")

    contenido = render_historia_pdf(
        db.get(Clinic, patient.clinic_id), patient, consultas, odontograma, actor.full_name, now_bogota(),
    )
    return contenido, f"historia_clinica_{patient.document_number}.pdf"


def rda_de_consulta(db: Session, request: Request, actor: User, entry_id: int) -> dict:
    """RDA (Res. 1888 de 2025) de una consulta en HL7 FHIR R4. Version preliminar, sin validar."""
    from app.clinical_history.rda import construir_rda
    from app.clinics.models import Clinic
    from app.odontogram.models import OdontogramEntry

    entry = db.get(ClinicalEntry, entry_id)
    if not entry or (actor.role.name != "super_admin" and entry.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Entrada no encontrada")
    appt = db.get(Appointment, entry.appointment_id)
    procedimientos = db.scalars(
        select(OdontogramEntry).where(OdontogramEntry.appointment_id == entry.appointment_id)
        .order_by(OdontogramEntry.created_at)
    ).all()
    notas = db.scalars(
        select(ClinicalNote).where(ClinicalNote.clinical_entry_id == entry.id).order_by(ClinicalNote.created_at)
    ).all()
    bundle, pendientes = construir_rda(
        entry, appt, db.get(Patient, entry.patient_id), db.get(User, entry.dentist_id),
        db.get(Clinic, entry.clinic_id), procedimientos, notas,
    )
    log_access(db, request, actor, entry.clinic_id, entry.patient_id, "historia.rda", resource_id=entry.id)
    return {
        "preliminar": True,
        "aviso": "Estructura segun la guia RDA del Ministerio de Salud; pendiente de validar con el validador oficial.",
        "pendientes": pendientes,
        "bundle": bundle,
    }
