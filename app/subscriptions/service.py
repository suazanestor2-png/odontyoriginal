import calendar
from datetime import date, timedelta

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clinics.models import Clinic
from app.core.dates import today_bogota
from app.identity.audit import log_event
from app.identity.models import User
from app.subscriptions.models import ClinicSubscription, SubscriptionPlan, SubscriptionRenewal
from app.subscriptions.schemas import (
    PlanUpdateIn,
    RenewIn,
    SubscriptionStatusOut,
)

GRACE_DAYS = 5      # dias de gracia despues del vencimiento (todo sigue funcionando)
TRIAL_DAYS = 30     # prueba gratis para clinicas nuevas o que ya existian
WARNING_DAYS = 7    # desde cuantos dias antes se considera "por vencer"

PLANES_INICIALES = (
    ("mensual", "Plan mensual", 1),
    ("anual", "Plan anual", 12),
)


def seed_subscription_plans(db: Session) -> None:
    existentes = {p.code for p in db.scalars(select(SubscriptionPlan)).all()}
    for code, name, months in PLANES_INICIALES:
        if code not in existentes:
            db.add(SubscriptionPlan(code=code, name=name, months=months, price=0, is_active=True))
    db.commit()


def add_months(d: date, months: int) -> date:
    mes = d.month - 1 + months
    anio = d.year + mes // 12
    mes = mes % 12 + 1
    dia = min(d.day, calendar.monthrange(anio, mes)[1])
    return date(anio, mes, dia)


def get_subscription(db: Session, clinic_id: int) -> ClinicSubscription | None:
    return db.scalar(select(ClinicSubscription).where(ClinicSubscription.clinic_id == clinic_id))


def ensure_trial(db: Session, clinic_id: int, hoy: date | None = None) -> ClinicSubscription:
    """Crea la suscripcion de prueba si la clinica todavia no tiene una (sin commit)."""
    sub = get_subscription(db, clinic_id)
    if sub:
        return sub
    hoy = hoy or today_bogota()
    sub = ClinicSubscription(
        clinic_id=clinic_id, plan_code=None, is_trial=True,
        current_period_start=hoy, current_period_end=hoy + timedelta(days=TRIAL_DAYS - 1),
    )
    db.add(sub)
    db.flush()
    return sub


def compute_status(sub: ClinicSubscription, hoy: date | None = None) -> dict:
    hoy = hoy or today_bogota()
    days_left = (sub.current_period_end - hoy).days
    fin = sub.current_period_end.strftime("%d/%m/%Y")
    if days_left > WARNING_DAYS:
        estado, gracia, mensaje = "activa", 0, f"Tu suscripcion esta activa hasta el {fin}."
    elif days_left >= 0:
        estado, gracia = "por_vencer", 0
        cuando = "hoy" if days_left == 0 else ("manana" if days_left == 1 else f"en {days_left} dias")
        mensaje = f"Tu suscripcion vence {cuando} ({fin}). Renuevala para no perder acceso."
    elif days_left >= -GRACE_DAYS:
        estado = "en_gracia"
        gracia = GRACE_DAYS + days_left + 1  # incluye el dia de hoy
        mensaje = (f"Tu suscripcion vencio el {fin}. Tienes {gracia} dia(s) de gracia; "
                   "despues la cuenta quedara en solo lectura.")
    else:
        estado, gracia = "solo_lectura", 0
        mensaje = (f"Tu suscripcion vencio el {fin}. La cuenta esta en modo solo lectura: puedes consultar "
                   "la informacion, pero no crear ni modificar nada hasta renovar.")
    return {"status": estado, "days_left": days_left, "grace_days_left": gracia,
            "read_only": estado == "solo_lectura", "message": mensaje}


def status_out(db: Session, sub: ClinicSubscription, hoy: date | None = None) -> SubscriptionStatusOut:
    plan = db.get(SubscriptionPlan, sub.plan_code) if sub.plan_code else None
    return SubscriptionStatusOut(
        clinic_id=sub.clinic_id,
        clinic_name=sub.clinic.name,
        plan_code=sub.plan_code,
        plan_name=plan.name if plan else ("Prueba gratis" if sub.is_trial else None),
        is_trial=sub.is_trial,
        current_period_start=sub.current_period_start,
        current_period_end=sub.current_period_end,
        **compute_status(sub, hoy),
    )


def is_read_only(db: Session, clinic_id: int | None) -> bool:
    if not clinic_id:
        return False
    sub = get_subscription(db, clinic_id)
    return bool(sub) and compute_status(sub)["read_only"]


def new_period(sub: ClinicSubscription, plan: SubscriptionPlan, hoy: date) -> tuple[date, date]:
    """
    Si renueva antes de quedar en solo lectura, el nuevo periodo sigue justo despues del anterior
    (los dias de gracia no se regalan). Si ya estaba en solo lectura, arranca desde hoy.
    """
    if (sub.current_period_end - hoy).days >= -GRACE_DAYS:
        # Tambien aplica a la prueba gratis: si paga antes de que termine, el plan empieza al terminarla
        inicio = sub.current_period_end + timedelta(days=1)
    else:
        inicio = hoy
    fin = add_months(inicio, plan.months) - timedelta(days=1)
    return inicio, fin


def my_subscription(db: Session, actor: User):
    """Estado de la suscripcion de mi clinica. El frontend lo usa para mostrar el aviso (banner)."""
    if not actor.clinic_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Tu usuario no pertenece a ninguna clinica")
    sub = ensure_trial(db, actor.clinic_id)
    db.commit()
    return status_out(db, sub)


def update_plan(code: str, data: PlanUpdateIn, db: Session, actor: User):
    plan = db.get(SubscriptionPlan, code)
    if not plan:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Plan no encontrado")
    for field, value in data.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(plan, field, value)
    db.commit()
    db.refresh(plan)
    log_event(db, "SUBSCRIPTION_PLAN_UPDATED", actor.id, f"plan={code} price={plan.price}")
    return plan


def list_subscriptions(status_filter: str | None, db: Session):
    """Todas las clinicas con su estado (para el panel del super_admin)."""
    hoy = today_bogota()
    subs = db.scalars(
        select(ClinicSubscription).join(Clinic, ClinicSubscription.clinic_id == Clinic.id)
        .order_by(ClinicSubscription.current_period_end)
    ).all()
    salida = [status_out(db, s, hoy) for s in subs]
    if status_filter:
        salida = [s for s in salida if s.status == status_filter]
    return salida


def renew_subscription(clinic_id: int, data: RenewIn, db: Session, actor: User):
    """Registra el pago de una clinica y extiende su suscripcion (1 mes o 1 año segun el plan)."""
    clinic = db.get(Clinic, clinic_id)
    if not clinic:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Clinica no encontrada")
    plan = db.get(SubscriptionPlan, data.plan_code)
    if not plan or not plan.is_active:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Plan no valido")

    hoy = today_bogota()
    paid_on = data.paid_on or hoy
    if paid_on > hoy:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "La fecha de pago no puede ser futura")

    sub = ensure_trial(db, clinic_id, hoy)
    inicio, fin = new_period(sub, plan, hoy)

    db.add(SubscriptionRenewal(
        clinic_id=clinic_id, plan_code=plan.code,
        amount=data.amount if data.amount is not None else plan.price,
        period_start=inicio, period_end=fin, paid_on=paid_on, method=data.method,
        reference=data.reference, notes=data.notes, created_by=actor.id,
    ))
    sub.plan_code = plan.code
    sub.is_trial = False
    sub.current_period_start = inicio
    sub.current_period_end = fin
    sub.alert_7d_sent = sub.alert_3d_sent = sub.alert_1d_sent = False
    sub.alert_grace_sent = sub.alert_readonly_sent = False
    sub.updated_by = actor.id
    db.commit()
    db.refresh(sub)
    log_event(db, "SUBSCRIPTION_RENEWED", actor.id, f"clinic={clinic_id} plan={plan.code} hasta={fin}")
    return status_out(db, sub, hoy)


def list_renewals(clinic_id: int, db: Session):
    return db.scalars(
        select(SubscriptionRenewal).where(SubscriptionRenewal.clinic_id == clinic_id)
        .order_by(SubscriptionRenewal.id.desc())
    ).all()


def list_plans(db: Session) -> list[SubscriptionPlan]:
    return db.scalars(select(SubscriptionPlan).order_by(SubscriptionPlan.months)).all()
