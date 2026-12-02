from sqlalchemy.orm import Session


def log_event(db: Session, action: str, user_id: int | None = None, detail: str | None = None, **extra) -> None:
    """Registra un evento en la bitacora (ver app/audit/service.py). Hace commit."""
    from app.audit.service import registrar

    registrar(db, action, user_id, detail, **extra)
