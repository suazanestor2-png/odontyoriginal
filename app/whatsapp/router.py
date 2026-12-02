from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_active_user, require_permission
from app.identity.models import User
from app.whatsapp import service
from app.whatsapp.schemas import WhatsAppLinkOut, WhatsAppPurposeOut

router = APIRouter(prefix="/whatsapp", tags=["WhatsApp"])

TEXTO = Query(None, max_length=1000, description="Mensaje propio. Si no se envia, se usa el sugerido")


@router.get("/purposes", response_model=list[WhatsAppPurposeOut])
def list_purposes(actor: User = Depends(get_active_user)):
    """Tipos de mensaje sugerido (para un selector en el frontend)."""
    return service.propositos()


@router.get("/patients/{patient_id}", response_model=WhatsAppLinkOut)
def patient_link(
    patient_id: int,
    text: str | None = TEXTO,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("patients.view")),
):
    """Enlace para abrir el chat del paciente (o de su acudiente si es menor). Queda en la auditoria."""
    return service.enlace_paciente(db, actor, patient_id, text)


@router.get("/appointments/{appointment_id}", response_model=WhatsAppLinkOut)
def appointment_link(
    appointment_id: int,
    purpose: str | None = Query(
        None, description="recordatorio, confirmacion, reprogramacion, cancelacion o inasistencia. "
                          "Si no se envia, se elige segun el estado de la cita",
    ),
    text: str | None = TEXTO,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("appointments.view")),
):
    """Enlace con el mensaje de la cita ya escrito (fecha, hora, odontologo y datos de la clinica)."""
    return service.enlace_cita(db, actor, appointment_id, purpose, text)


@router.get("/controls/{control_id}", response_model=WhatsAppLinkOut)
def control_link(
    control_id: int,
    text: str | None = TEXTO,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("controls.view")),
):
    """Enlace para recordarle al paciente un control pendiente."""
    return service.enlace_control(db, actor, control_id, text)
