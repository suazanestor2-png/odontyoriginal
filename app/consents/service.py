from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.clinics.models import Clinic
from app.consents.models import PatientConsent, PrivacyPolicy
from app.consents.schemas import (
    ConsentCreateIn,
    ConsentOut,
    ConsentRevokeIn,
    ConsentStatusOut,
    PendingPatientOut,
    PolicyCreateIn,
)
from app.identity.audit import log_event
from app.identity.models import User
from app.patients.models import Patient

# Texto base para que la clinica no arranque en blanco. Cada clinica debe revisarlo
# (idealmente con un abogado) y publicar su propia version con POST /consents/policies.
PLANTILLA = """AUTORIZACION PARA EL TRATAMIENTO DE DATOS PERSONALES

En cumplimiento de la Ley 1581 de 2012 y el Decreto 1377 de 2013 (compilado en el Decreto 1074 de 2015), autorizo de manera previa, expresa e informada a {clinica}{nit}, como responsable del tratamiento, para recolectar, almacenar, usar y circular mis datos personales, incluidos los datos sensibles relacionados con mi salud, con las siguientes finalidades: prestar los servicios odontologicos, elaborar y custodiar la historia clinica, agendar y recordar citas y controles, facturar los servicios prestados y cumplir las obligaciones legales del sector salud.

Declaro que se me informo que: (i) no estoy obligado a autorizar el tratamiento de datos sensibles; (ii) como titular tengo derecho a conocer, actualizar, rectificar y suprimir mis datos y a revocar esta autorizacion, salvo cuando exista un deber legal o contractual de conservarlos, como ocurre con la historia clinica; y (iii) puedo ejercer estos derechos ante la clinica por los canales de contacto que esta disponga.

Cuando el titular es menor de edad, esta autorizacion la otorga su representante legal, respetando el interes superior del menor."""


def get_current_policy(db: Session, clinic_id: int) -> PrivacyPolicy:
    """Version vigente de la politica de la clinica. Si no tiene ninguna, se crea la 1.0 con la plantilla."""
    policy = db.scalar(
        select(PrivacyPolicy).where(PrivacyPolicy.clinic_id == clinic_id, PrivacyPolicy.is_current.is_(True))
    )
    if policy:
        return policy
    clinic = db.get(Clinic, clinic_id)
    nit = f" (NIT {clinic.nit}-{clinic.nit_dv})" if clinic.nit else ""
    policy = PrivacyPolicy(clinic_id=clinic_id, version="1.0", text=PLANTILLA.format(clinica=clinic.name, nit=nit),
                           is_current=True)
    db.add(policy)
    db.flush()
    return policy


def latest_consent(db: Session, patient_id: int) -> PatientConsent | None:
    return db.scalar(
        select(PatientConsent).where(PatientConsent.patient_id == patient_id)
        .order_by(PatientConsent.accepted_at.desc(), PatientConsent.id.desc())
    )


def consent_out(c: PatientConsent) -> ConsentOut:
    return ConsentOut(
        id=c.id,
        patient_id=c.patient_id,
        patient_name=c.patient.full_name,
        policy_id=c.policy_id,
        policy_version=c.policy.version,
        method=c.method,
        accepted_at=c.accepted_at,
        signer_name=c.signer_name,
        signer_document=c.signer_document,
        signer_relationship=c.signer_relationship,
        evidence_url=c.evidence_url,
        notes=c.notes,
        is_valid=c.revoked_at is None,
        revoked_at=c.revoked_at,
        revoke_reason=c.revoke_reason,
        created_by=c.created_by,
    )


def _ahora():
    return datetime.now(UTC).replace(tzinfo=None)


def _clinica(actor: User) -> int:
    if not actor.clinic_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Tu usuario no pertenece a ninguna clinica")
    return actor.clinic_id


def _paciente(db: Session, patient_id: int, actor: User) -> Patient:
    patient = db.get(Patient, patient_id)
    if not patient or (actor.role.name != "super_admin" and patient.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Paciente no encontrado")
    return patient


def current_policy(db: Session, actor: User):
    """Texto vigente que se le muestra al paciente para que lo autorice."""
    policy = get_current_policy(db, _clinica(actor))
    db.commit()
    return policy


def list_policies(db: Session, actor: User):
    clinic_id = _clinica(actor)
    get_current_policy(db, clinic_id)
    db.commit()
    return db.scalars(
        select(PrivacyPolicy).where(PrivacyPolicy.clinic_id == clinic_id).order_by(PrivacyPolicy.id.desc())
    ).all()


def publish_policy(data: PolicyCreateIn, db: Session, actor: User):
    """Publica una version nueva de la politica. Las anteriores se conservan (son prueba de lo que se acepto)."""
    clinic_id = _clinica(actor)
    get_current_policy(db, clinic_id)
    repetida = db.scalar(select(PrivacyPolicy).where(
        PrivacyPolicy.clinic_id == clinic_id, PrivacyPolicy.version == data.version.strip()
    ))
    if repetida:
        raise HTTPException(status.HTTP_409_CONFLICT, "Ya existe una politica con esa version")

    db.execute(update(PrivacyPolicy).where(PrivacyPolicy.clinic_id == clinic_id).values(is_current=False))
    policy = PrivacyPolicy(clinic_id=clinic_id, version=data.version.strip(), text=data.text.strip(),
                           is_current=True, created_by=actor.id)
    db.add(policy)
    db.commit()
    db.refresh(policy)
    log_event(db, "PRIVACY_POLICY_PUBLISHED", actor.id, f"clinic={clinic_id} version={policy.version}")
    return policy


def register_consent(data: ConsentCreateIn, db: Session, actor: User):
    """Registra que el paciente (o su acudiente) autorizo la politica vigente."""
    patient = _paciente(db, data.patient_id, actor)

    if patient.is_minor:
        if not (data.signer_name and data.signer_document and data.signer_relationship):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "El paciente es menor de edad: la autorizacion la firma su acudiente "
                "(signer_name, signer_document y signer_relationship son obligatorios)",
            )
        nombre, documento, parentesco = data.signer_name, data.signer_document, data.signer_relationship
    else:
        nombre = data.signer_name or patient.full_name
        documento = data.signer_document or patient.document_number
        parentesco = data.signer_relationship

    actual = latest_consent(db, patient.id)
    policy = get_current_policy(db, patient.clinic_id)
    if actual and actual.revoked_at is None and actual.policy_id == policy.id:
        raise HTTPException(status.HTTP_409_CONFLICT, "El paciente ya autorizo la version vigente de la politica")

    consent = PatientConsent(
        clinic_id=patient.clinic_id, patient_id=patient.id, policy_id=policy.id, method=data.method,
        accepted_at=_ahora(), signer_name=nombre.strip(), signer_document=documento.strip(),
        signer_relationship=parentesco, evidence_url=data.evidence_url, notes=data.notes, created_by=actor.id,
    )
    db.add(consent)
    db.commit()
    db.refresh(consent)
    log_event(db, "CONSENT_REGISTERED", actor.id, f"patient={patient.id} consent={consent.id} version={policy.version}")
    return consent_out(consent)


def consent_status(patient_id: int, db: Session, actor: User):
    """Si el paciente tiene autorizacion vigente (el frontend lo usa para mostrar un aviso)."""
    patient = _paciente(db, patient_id, actor)
    policy = get_current_policy(db, patient.clinic_id)
    db.commit()
    consent = latest_consent(db, patient.id)
    valida = consent is not None and consent.revoked_at is None
    return ConsentStatusOut(
        patient_id=patient.id,
        patient_name=patient.full_name,
        has_valid_consent=valida,
        needs_update=valida and consent.policy_id != policy.id,
        current_policy_version=policy.version,
        consent=consent_out(consent) if consent else None,
    )


def consent_history(patient_id: int, db: Session, actor: User):
    patient = _paciente(db, patient_id, actor)
    consents = db.scalars(
        select(PatientConsent).where(PatientConsent.patient_id == patient.id).order_by(PatientConsent.id.desc())
    ).all()
    return [consent_out(c) for c in consents]


def revoke_consent(consent_id: int, data: ConsentRevokeIn, db: Session, actor: User):
    """
    El paciente retira su autorizacion (derecho del titular, Ley 1581). La historia clinica NO se
    borra: la clinica tiene el deber legal de conservarla.
    """
    consent = db.get(PatientConsent, consent_id)
    if not consent or (actor.role.name != "super_admin" and consent.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Autorizacion no encontrada")
    if consent.revoked_at is not None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "La autorizacion ya estaba revocada")

    consent.revoked_at = _ahora()
    consent.revoke_reason = data.reason.strip()
    consent.revoked_by = actor.id
    db.commit()
    db.refresh(consent)
    log_event(db, "CONSENT_REVOKED", actor.id, f"patient={consent.patient_id} consent={consent.id}")
    return consent_out(consent)


def pending_consents(db: Session, actor: User) -> list[PendingPatientOut]:
    """Pacientes sin autorizacion valida o que autorizaron una version anterior de la politica."""
    clinic_id = _clinica(actor)
    policy = get_current_policy(db, clinic_id)
    db.commit()

    ultima = (
        select(PatientConsent.patient_id, func.max(PatientConsent.id).label("consent_id"))
        .where(PatientConsent.clinic_id == clinic_id)
        .group_by(PatientConsent.patient_id)
        .subquery()
    )
    filas = db.execute(
        select(Patient, PatientConsent)
        .outerjoin(ultima, ultima.c.patient_id == Patient.id)
        .outerjoin(PatientConsent, PatientConsent.id == ultima.c.consent_id)
        .where(Patient.clinic_id == clinic_id)
        .order_by(Patient.full_name)
    ).all()

    pendientes = []
    for patient, consent in filas:
        if consent is None:
            motivo = "sin_autorizacion"
        elif consent.revoked_at is not None:
            motivo = "revocada"
        elif consent.policy_id != policy.id:
            motivo = "version_anterior"
        else:
            continue
        pendientes.append(PendingPatientOut(
            patient_id=patient.id, patient_name=patient.full_name,
            document=f"{patient.document_type} {patient.document_number}",
            phone_number=patient.phone_number, reason=motivo,
        ))
    return pendientes
