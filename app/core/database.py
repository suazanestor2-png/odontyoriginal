from fastapi import Request
from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

engine = create_engine(
    settings.DATABASE_URL,
    pool_pre_ping=True,   # detecta conexiones caídas antes de usarlas
    pool_size=5,          # Supabase gratis limita conexiones; mantenlo pequeño
    max_overflow=5,
    pool_recycle=300,     # renueva conexiones cada 5 min (el pooler cierra las inactivas)
)
SessionLocal = sessionmaker(bind=engine, autoflush=False)


class Base(DeclarativeBase):
    pass


def get_db(request: Request):
    db = SessionLocal()
    # Datos de quien hace la peticion: los usa la bitacora de auditoria y el llenado automatico
    # de created_by / updated_by (el user_id lo agrega get_current_user al autenticar).
    from app.core.rate_limit import ip_real

    db.info["ip"] = ip_real(request)
    db.info["user_agent"] = (request.headers.get("user-agent") or "")[:255] or None
    try:
        yield db
    finally:
        db.close()


@event.listens_for(Session, "before_flush")
def _llenar_autor(session: Session, flush_context, instances) -> None:
    """Quien creo o modifico cada registro, sin tener que acordarse en cada servicio."""
    from app.core.mixins import AuditMixin

    user_id = session.info.get("user_id")
    if user_id is None:
        return
    for obj in session.new:
        if isinstance(obj, AuditMixin) and obj.created_by is None:
            obj.created_by = user_id
            if obj.updated_by is None:
                obj.updated_by = user_id
    for obj in session.dirty:
        if isinstance(obj, AuditMixin) and session.is_modified(obj, include_collections=False):
            obj.updated_by = user_id
