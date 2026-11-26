from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_active_user, require_permission
from app.identity.models import User
from app.subscriptions import service
from app.subscriptions.schemas import (
    PlanOut,
    PlanUpdateIn,
    RenewalOut,
    RenewIn,
    SubscriptionStatusOut,
)

router = APIRouter(prefix="/subscriptions", tags=["Suscripciones"])


@router.get("/me", response_model=SubscriptionStatusOut)
def my_subscription(
    db: Session = Depends(get_db),
    actor: User = Depends(get_active_user),
):
    """Estado de la suscripcion de mi clinica. El frontend lo usa para mostrar el aviso (banner)."""
    return service.my_subscription(db, actor)


@router.get("/plans", response_model=list[PlanOut])
def list_plans(
    db: Session = Depends(get_db),
    actor: User = Depends(get_active_user),
):
    return service.list_plans(db)


@router.patch("/plans/{code}", response_model=PlanOut)
def update_plan(
    code: str,
    data: PlanUpdateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("subscriptions.manage")),
):
    return service.update_plan(code, data, db, actor)


@router.get("", response_model=list[SubscriptionStatusOut])
def list_subscriptions(
    status_filter: str | None = Query(None, alias="status", pattern=r"^(activa|por_vencer|en_gracia|solo_lectura)$"),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("subscriptions.manage")),
):
    """Todas las clinicas con su estado (para el panel del super_admin)."""
    return service.list_subscriptions(status_filter, db)


@router.post("/{clinic_id}/renew", response_model=SubscriptionStatusOut)
def renew_subscription(
    clinic_id: int,
    data: RenewIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("subscriptions.manage")),
):
    """Registra el pago de una clinica y extiende su suscripcion (1 mes o 1 año segun el plan)."""
    return service.renew_subscription(clinic_id, data, db, actor)


@router.get("/{clinic_id}/renewals", response_model=list[RenewalOut])
def list_renewals(
    clinic_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("subscriptions.manage")),
):
    return service.list_renewals(clinic_id, db)
