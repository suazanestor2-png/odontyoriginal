
from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_active_user, require_permission
from app.identity.models import User
from app.notifications import service
from app.notifications.schemas import NotificationCreateIn, NotificationOut, ReadAllOut, UnreadCountOut

router = APIRouter(prefix="/notifications", tags=["Notificaciones"])


@router.get("", response_model=list[NotificationOut])
def list_my_notifications(
    response: Response,
    unread_only: bool = Query(default=False),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(get_active_user),
):
    items, total = service.list_my_notifications(unread_only, limit, offset, db, actor)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/unread-count", response_model=UnreadCountOut)
def unread_count(
    db: Session = Depends(get_db),
    actor: User = Depends(get_active_user),
):
    """Numero para el globito de la campana."""
    return service.unread_count(db, actor)


@router.patch("/read-all", response_model=ReadAllOut)
def mark_all_read(
    db: Session = Depends(get_db),
    actor: User = Depends(get_active_user),
):
    """Marca como leidas todas las notificaciones del usuario actual."""
    return service.mark_all_read(db, actor)


@router.patch("/{notification_id}/read", response_model=NotificationOut)
def mark_notification_read(
    notification_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(get_active_user),
):
    return service.mark_notification_read(notification_id, db, actor)


@router.post("", response_model=NotificationOut, status_code=status.HTTP_201_CREATED)
def create_notification(
    data: NotificationCreateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("notifications.create")),
):
    return service.create_notification(data, db, actor)
