"""Enlaces de WhatsApp (wa.me): abren el chat del paciente con un mensaje ya escrito.

No se envia nada desde el servidor: la recepcionista abre el enlace y le da Enviar en su WhatsApp.
"""
import re
from datetime import date, time
from urllib.parse import quote

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.appointments.models import Appointment
from app.appointments.service import get_appt_or_404
from app.audit.service import registrar
from app.clinics.models import Clinic
from app.consents.service import latest_consent
from app.controls.models import PatientControl
from app.controls.service import get_control_or_404
from app.identity.models import User
from app.patients.models import Patient
from app.patients.service import paciente_de_mi_clinica
from app.whatsapp.schemas import WhatsAppLinkOut, WhatsAppPurposeOut

_DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
          "octubre", "noviembre", "diciembre"]

# codigo -> (descripcion, a que aplica)
PROPOSITOS: dict[str, tuple[str, str]] = {
    "general": ("Mensaje general", "paciente"),
    "recordatorio": ("Recordatorio de la cita", "cita"),
    "confirmacion": ("Pedir confirmacion de asistencia", "cita"),
    "reprogramacion": ("Avisar que la cita se reprogramo", "cita"),
    "cancelacion": ("Avisar que la cita se cancelo", "cita"),
    "inasistencia": ("El paciente no asistio: invitar a reagendar", "cita"),
    "control": ("Recordar el control pendiente", "control"),
}
MAX_TEXTO = 1000


def numero_whatsapp(telefono: str | None) -> str | None:
    """Celular colombiano en formato internacional sin '+', ej. '573101234567'. None si no sirve."""
    digitos = re.sub(r"\D", "", telefono or "")
    if len(digitos) == 12 and digitos.startswith("573"):
        return digitos
    if len(digitos) == 10 and digitos.startswith("3"):
        return "57" + digitos
    return None


def _mostrar(numero: str) -> str:
    return f"+{numero[:2]} {numero[2:5]} {numero[5:8]} {numero[8:]}"


def _fecha(d: date) -> str:
    return f"{_DIAS[d.weekday()]} {d.day} de {_MESES[d.month - 1]}"


def _hora(t: time) -> str:
    h = t.hour % 12 or 12
    return f"{h}:{t.minute:02d} {'a. m.' if t.hour < 12 else 'p. m.'}"


def _primer_nombre(nombre: str) -> str:
    return (nombre or "").strip().split(" ")[0].capitalize()


def _destinatario(patient: Patient) -> tuple[str, str, str]:
    """(numero, nombre, tipo). Si es menor y tiene acudiente con celular, se le escribe al acudiente."""
    if patient.is_minor and numero_whatsapp(patient.guardian_phone):
        return numero_whatsapp(patient.guardian_phone), patient.guardian_full_name or patient.full_name, "acudiente"
    numero = numero_whatsapp(patient.phone_number)
    if not numero:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "PHONE_NOT_WHATSAPP", "message": "El telefono del paciente no es un celular colombiano "
                                                       "(10 digitos que empiezan por 3). Actualizalo en su ficha."},
        )
    return numero, patient.full_name, "paciente"


def _firma(clinic: Clinic) -> str:
    partes = [clinic.name]
    if clinic.address:
        partes.append(clinic.address + (f", {clinic.city}" if clinic.city else ""))
    if clinic.phone:
        partes.append(f"Tel. {clinic.phone}")
    return "\n".join(partes)


def _mensaje(proposito: str, patient: Patient, tipo: str, nombre: str, clinic: Clinic,
             appt: Appointment | None = None, control: PatientControl | None = None) -> str:
    """Texto sugerido. La recepcionista lo puede cambiar en WhatsApp antes de enviarlo."""
    paciente = _primer_nombre(patient.full_name)
    saludo = f"Hola {_primer_nombre(nombre)}, te escribimos de {clinic.name}."
    cuerpo = ""
    if appt is not None:
        cita = f"la cita de {paciente}" if tipo == "acudiente" else "tu cita"
        cuando = f"el {_fecha(appt.scheduled_date)} a las {_hora(appt.start_time)}"
        con = f" con {appt.dentist.full_name}" if appt.dentist else ""
        cuerpo = {
            "recordatorio": f"Te recordamos {cita} {cuando}{con}. Por favor llega 10 minutos antes.",
            "confirmacion": f"Queremos confirmar {cita} {cuando}{con}. "
                            "Respóndenos SÍ para confirmarla o NO si necesitas cambiarla.",
            "reprogramacion": f"{cita[0].upper() + cita[1:]} quedó reprogramada para {cuando}{con}. "
                              "Si no te queda bien, respóndenos y buscamos otro horario.",
            "cancelacion": f"{cita[0].upper() + cita[1:]} del {_fecha(appt.scheduled_date)} quedó cancelada. "
                           "Si quieres agendar una nueva, respóndenos por aquí.",
            "inasistencia": f"Notamos que no fue posible asistir a {cita} del {_fecha(appt.scheduled_date)}. "
                            "Si quieres reagendarla, respóndenos por aquí.",
        }[proposito]
    elif control is not None:
        a_quien = f"a {paciente} le" if tipo == "acudiente" else "te"
        motivo = control.reason.strip().rstrip(".")
        cuerpo = (f"Te recordamos que {a_quien} corresponde un control desde el {_fecha(control.due_date)}: "
                  f"{motivo}. Respóndenos para agendarlo.")
    partes = [saludo, cuerpo, _firma(clinic)] if cuerpo else [saludo, _firma(clinic)]
    return "\n\n".join(partes)


def _armar(db: Session, actor: User, patient: Patient, proposito: str, texto: str | None, detalle: str,
           appt: Appointment | None = None, control: PatientControl | None = None) -> WhatsAppLinkOut:
    numero, nombre, tipo = _destinatario(patient)
    clinic = db.get(Clinic, patient.clinic_id)
    mensaje = (texto or "").strip()[:MAX_TEXTO] or _mensaje(proposito, patient, tipo, nombre, clinic, appt, control)
    consent = latest_consent(db, patient.id)
    consentimiento = consent is not None and consent.revoked_at is None
    registrar(db, "WHATSAPP_OPENED", actor.id, f"{detalle} motivo={proposito} destino={tipo}"[:300],
              clinic_id=patient.clinic_id)
    return WhatsAppLinkOut(
        url=f"https://wa.me/{numero}?text={quote(mensaje, safe='')}",
        phone=_mostrar(numero),
        recipient_name=nombre,
        recipient_type=tipo,
        purpose=proposito,
        message=mensaje,
        consent_valid=consentimiento,
        aviso=None if consentimiento else (
            "El paciente no tiene autorizacion de tratamiento de datos vigente (Ley 1581). "
            "Usa este canal solo para temas de su atencion y registra la autorizacion."
        ),
    )


def _validar_proposito(proposito: str, aplica: tuple[str, ...]) -> None:
    if PROPOSITOS.get(proposito, ("", ""))[1] not in aplica:
        validos = [c for c, (_, a) in PROPOSITOS.items() if a in aplica]
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"purpose debe ser uno de: {', '.join(validos)}")


def enlace_paciente(db: Session, actor: User, patient_id: int, texto: str | None) -> WhatsAppLinkOut:
    patient = paciente_de_mi_clinica(db, patient_id, actor)
    return _armar(db, actor, patient, "general", texto, f"patient={patient.id}")


def proposito_por_estado(appt: Appointment) -> str:
    return {"cancelada": "cancelacion", "no_asistio": "inasistencia"}.get(appt.status, "recordatorio")


def enlace_cita(
    db: Session, actor: User, appointment_id: int, proposito: str | None, texto: str | None,
) -> WhatsAppLinkOut:
    appt = get_appt_or_404(db, appointment_id, actor)
    proposito = proposito or proposito_por_estado(appt)
    _validar_proposito(proposito, ("cita",))
    return _armar(db, actor, appt.patient, proposito, texto,
                  f"appointment={appt.id} patient={appt.patient_id}", appt=appt)


def enlace_control(db: Session, actor: User, control_id: int, texto: str | None) -> WhatsAppLinkOut:
    control = get_control_or_404(db, control_id, actor)
    return _armar(db, actor, control.patient, "control", texto,
                  f"control={control.id} patient={control.patient_id}", control=control)


def propositos() -> list[WhatsAppPurposeOut]:
    return [WhatsAppPurposeOut(code=c, label=lbl, applies_to=a) for c, (lbl, a) in PROPOSITOS.items()]
