"""Bitacora de auditoria: registrar eventos y consultarlos con filtros."""
import csv
import io
import logging
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.audit.catalog import ACCIONES, CATEGORIAS, ENTIDADES, ENTRY_POR_ACCION, describir
from app.audit.schemas import AuditActionOut, AuditEventOut
from app.clinics.models import Clinic
from app.core.dates import limites_utc
from app.identity.models import AuditLog, User

logger = logging.getLogger(__name__)
BOGOTA = ZoneInfo("America/Bogota")
UTC = ZoneInfo("UTC")
_CLAVE_VALOR = re.compile(r"\b([a-z_]+)=(\d+)\b")
MAX_EXPORTACION = 5000


def _entidad(action: str, detail: str | None, user_id: int | None) -> tuple[str | None, int | None, int | None]:
    """(entity_type, entity_id, clinic_id) a partir del detalle, ej. 'appointment=15' -> ('appointment', 15)."""
    entity_type = entity_id = clinic_id = None
    for clave, valor in _CLAVE_VALOR.findall(detail or ""):
        if clave == "clinic" and clinic_id is None:
            clinic_id = int(valor)
        tipo = ENTRY_POR_ACCION.get(action) if clave == "entry" else ENTIDADES.get(clave)
        if tipo and entity_type is None:
            entity_type, entity_id = tipo, int(valor)
    if entity_type is None and user_id is not None and action.startswith(
        ("LOGIN", "ACCOUNT", "PASSWORD", "MFA", "PROFILE", "SESSION", "LOGOUT")
    ):
        entity_type, entity_id = "user", user_id
    return entity_type, entity_id, clinic_id


def registrar(
    db: Session,
    action: str,
    user_id: int | None = None,
    detail: str | None = None,
    *,
    clinic_id: int | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
) -> None:
    """Guarda un evento (hace commit). La IP y el navegador salen de la peticion actual."""
    tipo, ident, clinica_detalle = _entidad(action, detail, user_id)
    if clinic_id is None:
        clinic_id = clinica_detalle
    if clinic_id is None and (entity_type or tipo) == "user":
        # Ej. el super_admin crea un usuario de una clinica: el evento es de esa clinica
        afectado = db.get(User, entity_id if entity_type else ident)
        clinic_id = afectado.clinic_id if afectado else None
    if clinic_id is None and (entity_type or tipo) == "patient":
        from app.patients.models import Patient

        paciente = db.get(Patient, entity_id if entity_type else ident)
        clinic_id = paciente.clinic_id if paciente else None
    if clinic_id is None and user_id is not None:
        autor = db.get(User, user_id)
        clinic_id = autor.clinic_id if autor else None
    db.add(AuditLog(
        action=action,
        user_id=user_id,
        clinic_id=clinic_id,
        entity_type=entity_type or tipo,
        entity_id=entity_id if entity_type else ident,
        detail=(detail or None) and detail[:300],
        ip_address=db.info.get("ip"),
        user_agent=db.info.get("user_agent"),
    ))
    db.commit()


# ---------- Consulta ----------

def _a_bogota(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC).astimezone(BOGOTA)


def _evento_out(log: AuditLog, clinicas: dict[int, str]) -> AuditEventOut:
    etiqueta, categoria = describir(log.action)
    user = log.user
    return AuditEventOut(
        id=log.id,
        created_at=log.created_at.replace(tzinfo=UTC),
        local_datetime=_a_bogota(log.created_at),
        user_id=log.user_id,
        user_name=user.full_name if user else None,
        user_email=user.email if user else None,
        user_role=user.role.name if user and user.role else None,
        clinic_id=log.clinic_id,
        clinic_name=clinicas.get(log.clinic_id) if log.clinic_id else None,
        action=log.action,
        action_label=etiqueta,
        category=categoria,
        entity_type=log.entity_type,
        entity_id=log.entity_id,
        detail=log.detail,
        ip_address=log.ip_address,
        user_agent=log.user_agent,
    )


def _consulta(
    db: Session,
    actor: User,
    *,
    user_id: int | None = None,
    action: str | None = None,
    category: str | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
    clinic_id: int | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    q: str | None = None,
):
    query = select(AuditLog)
    if actor.role.name == "super_admin":
        if clinic_id is not None:
            query = query.where(AuditLog.clinic_id == clinic_id)
    else:
        # El admin de una clinica solo ve lo que paso en su clinica
        query = query.where(AuditLog.clinic_id == actor.clinic_id)
    if user_id is not None:
        query = query.where(AuditLog.user_id == user_id)
    if action:
        query = query.where(AuditLog.action == action)
    if category:
        codigos = [c for c, (_, cat) in ACCIONES.items() if cat == category]
        query = query.where(AuditLog.action.in_(codigos))
    if entity_type:
        query = query.where(AuditLog.entity_type == entity_type)
    if entity_id is not None:
        query = query.where(AuditLog.entity_id == entity_id)
    if from_date and to_date and from_date > to_date:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "from_date no puede ser posterior a to_date")
    # Las fechas del filtro son dias de Bogota; en la base se guarda en UTC
    desde, hasta = limites_utc(from_date, to_date)
    if from_date:
        query = query.where(AuditLog.created_at >= desde)
    if to_date:
        query = query.where(AuditLog.created_at < hasta)
    if q:
        like = f"%{q.strip()}%"
        query = query.outerjoin(User, AuditLog.user_id == User.id).where(
            or_(AuditLog.detail.ilike(like), User.full_name.ilike(like), User.email.ilike(like),
                AuditLog.ip_address.ilike(like))
        )
    return query


def _nombres_clinicas(db: Session, logs: list[AuditLog]) -> dict[int, str]:
    ids = {log.clinic_id for log in logs if log.clinic_id}
    if not ids:
        return {}
    return dict(db.execute(select(Clinic.id, Clinic.name).where(Clinic.id.in_(ids))).all())


def listar_eventos(db: Session, actor: User, limit: int, offset: int, **filtros) -> tuple[list[AuditEventOut], int]:
    query = _consulta(db, actor, **filtros)
    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    logs = db.scalars(
        query.options(joinedload(AuditLog.user).joinedload(User.role))
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit).offset(offset)
    ).unique().all()
    clinicas = _nombres_clinicas(db, logs)
    return [_evento_out(log, clinicas) for log in logs], total


def exportar_csv(db: Session, actor: User, **filtros) -> tuple[str, str]:
    eventos, total = listar_eventos(db, actor, MAX_EXPORTACION, 0, **filtros)
    salida = io.StringIO()
    salida.write("﻿")  # BOM: Excel abre bien las tildes
    w = csv.writer(salida)
    w.writerow(["Fecha y hora (Bogota)", "Usuario", "Correo", "Rol", "Clinica", "Categoria", "Accion",
                "Registro", "Id registro", "Detalle", "IP", "Navegador"])
    for e in eventos:
        w.writerow([e.local_datetime.strftime("%Y-%m-%d %H:%M:%S"), e.user_name or "", e.user_email or "",
                    e.user_role or "", e.clinic_name or "", e.category, e.action_label, e.entity_type or "",
                    e.entity_id or "", e.detail or "", e.ip_address or "", e.user_agent or ""])
    registrar(db, "AUDIT_EXPORTED", actor.id, f"filas={len(eventos)} total={total}")
    nombre = f"auditoria_{datetime.now(BOGOTA):%Y%m%d_%H%M}.csv"
    return salida.getvalue(), nombre


def acciones() -> list[AuditActionOut]:
    return [AuditActionOut(code=c, label=lbl, category=cat) for c, (lbl, cat) in sorted(ACCIONES.items())]


def categorias() -> list[str]:
    return CATEGORIAS
