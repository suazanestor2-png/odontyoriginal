from pydantic import BaseModel


class WhatsAppLinkOut(BaseModel):
    url: str  # https://wa.me/57XXXXXXXXXX?text=... -> abre el chat con el mensaje escrito
    phone: str  # +57 310 123 4567 (para mostrar)
    recipient_name: str
    recipient_type: str  # "paciente" o "acudiente" (si el paciente es menor)
    purpose: str
    message: str
    consent_valid: bool  # el paciente tiene autorizacion de datos vigente (Ley 1581)
    aviso: str | None = None


class WhatsAppPurposeOut(BaseModel):
    code: str
    label: str
    applies_to: str  # "paciente", "cita" o "control"
