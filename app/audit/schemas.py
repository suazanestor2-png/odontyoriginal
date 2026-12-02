from datetime import datetime

from pydantic import BaseModel


class AuditEventOut(BaseModel):
    id: int
    created_at: datetime  # UTC (con zona)
    local_datetime: datetime  # misma hora en Bogota (con zona -05:00), lista para mostrar
    user_id: int | None
    user_name: str | None
    user_email: str | None
    user_role: str | None
    clinic_id: int | None
    clinic_name: str | None
    action: str
    action_label: str
    category: str
    entity_type: str | None
    entity_id: int | None
    detail: str | None
    ip_address: str | None
    user_agent: str | None


class AuditActionOut(BaseModel):
    code: str
    label: str
    category: str
