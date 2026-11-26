from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.identity.models import Role, User
from app.notifications.models import Notification
from app.notifications.schemas import NotificationCreateIn, NotificationOut, ReadAllOut, UnreadCountOut


def clinic_staff(db: Session, clinic_id: int, roles: tuple[str, ...]) -> list[User]:
    """Usuarios activos de la clinica con alguno de esos roles, probando en orden (el primero que tenga gente)."""
    for rol in roles:
        usuarios = db.scalars(
            select(User).join(Role, User.role_id == Role.id).where(
                User.clinic_id == clinic_id, User.is_active.is_(True), Role.name == rol,
            )
        ).all()
        if usuarios:
            return list(usuarios)
    return []


def notify(db: Session, users: list[User], clinic_id: int, type_: str, title: str, message: str,
           patient_id: int | None = None, appointment_id: int | None = None) -> None:
    """Agrega una notificacion interna (campanita) para cada usuario. No hace commit."""
    for user in users:
        db.add(Notification(
            clinic_id=clinic_id, user_id=user.id, type=type_, title=title, message=message,
            patient_id=patient_id, appointment_id=appointment_id,
        ))


def _to_out(n: Notification) -> NotificationOut:
    return NotificationOut(
        id=n.id,
        user_id=n.user_id,
        type=n.type,
        title=n.title,
        message=n.message,
        appointment_id=n.appointment_id,
        patient_id=n.patient_id,
        is_read=n.is_read,
        read_at=n.read_at,
        created_at=n.created_at,
    )


def list_my_notifications(unread_only: bool, limit: int, offset: int, db: Session, actor: User):
    query = select(Notification).where(Notification.user_id == actor.id)
    if unread_only:
        query = query.where(Notification.is_read.is_(False))

    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    items = db.scalars(query.order_by(Notification.created_at.desc()).limit(limit).offset(offset)).all()

    return [_to_out(n) for n in items], total


def unread_count(db: Session, actor: User):
    """Numero para el globito de la campana."""
    total = db.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.user_id == actor.id, Notification.is_read.is_(False)
        )
    )
    return UnreadCountOut(unread=total)


def mark_all_read(db: Session, actor: User):
    """Marca como leidas todas las notificaciones del usuario actual."""
    result = db.execute(
        update(Notification)
        .where(Notification.user_id == actor.id, Notification.is_read.is_(False))
        .values(is_read=True, read_at=datetime.now(UTC).replace(tzinfo=None))
    )
    db.commit()
    return ReadAllOut(updated=result.rowcount)


def mark_notification_read(notification_id: int, db: Session, actor: User):
    notif = db.get(Notification, notification_id)
    if not notif or notif.user_id != actor.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Notificacion no encontrada")

    if not notif.is_read:
        notif.is_read = True
        notif.read_at = datetime.now(UTC).replace(tzinfo=None)
        db.commit()
        db.refresh(notif)

    return _to_out(notif)


def create_notification(data: NotificationCreateIn, db: Session, actor: User):
    recipient = db.get(User, data.user_id)
    if not recipient or (actor.role.name != "super_admin" and recipient.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Usuario destinatario no encontrado")

    notif = Notification(
        clinic_id=recipient.clinic_id,
        user_id=data.user_id,
        type=data.type,
        title=data.title,
        message=data.message,
        appointment_id=data.appointment_id,
        patient_id=data.patient_id,
        created_by=actor.id,
    )
    db.add(notif)
    db.commit()
    db.refresh(notif)
    return _to_out(notif)
