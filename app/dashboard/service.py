"""Pantalla de inicio: todo lo que muestra el resumen del dia en una sola consulta."""
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.appointments.models import Appointment
from app.billing.models import Invoice, Payment
from app.clinics.models import Clinic
from app.controls.models import PatientControl
from app.core.dates import limites_utc, now_bogota, today_bogota
from app.dashboard.schemas import (
    AgendaItemOut,
    AppointmentsTodayOut,
    ControlsCardOut,
    DashboardOut,
    DayIncomeOut,
    FinanceCardOut,
    PatientsCardOut,
)
from app.identity.models import User
from app.identity.permissions import effective_permissions
from app.notifications.models import Notification
from app.patients.models import Patient
from app.reports.service import change, income_total

ESTADOS = ("programada", "confirmada", "atendida", "cancelada", "no_asistio")
DIAS_CORTOS = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
         "octubre", "noviembre", "diciembre"]


def _saludo() -> str:
    hora = now_bogota().hour
    return "Buenos días" if hora < 12 else "Buenas tardes" if hora < 19 else "Buenas noches"


def _iniciales(nombre: str) -> str:
    partes = [p for p in (nombre or "").split() if p]
    return "".join(p[0] for p in partes[:2]).upper() or "?"


def _scope(query, model, clinic_id: int | None):
    return query.where(model.clinic_id == clinic_id) if clinic_id is not None else query


def _agenda(db: Session, clinic_id: int | None, dentist_id: int | None, hoy: date):
    q = _scope(select(Appointment), Appointment, clinic_id).where(Appointment.scheduled_date == hoy)
    if dentist_id is not None:
        q = q.where(Appointment.dentist_id == dentist_id)
    citas = db.scalars(
        q.options(joinedload(Appointment.patient), joinedload(Appointment.dentist)).order_by(Appointment.start_time)
    ).all()
    por_estado = {e: 0 for e in ESTADOS}
    for c in citas:
        por_estado[c.status] = por_estado.get(c.status, 0) + 1
    resumen = AppointmentsTodayOut(
        total=len(citas),
        pending_confirmation=por_estado["programada"],
        by_status=por_estado,
        dentists=len({c.dentist_id for c in citas if c.status != "cancelada"}),
    )
    agenda = [
        AgendaItemOut(
            id=c.id, start_time=c.start_time, end_time=c.end_time, patient_id=c.patient_id,
            patient_name=c.patient.full_name, patient_initials=_iniciales(c.patient.full_name), reason=c.reason,
            dentist_id=c.dentist_id, dentist_name=c.dentist.full_name if c.dentist else "", status=c.status,
        )
        for c in citas
    ]
    return resumen, agenda


def _pacientes(db: Session, clinic_id: int | None, hoy: date) -> PatientsCardOut:
    total = db.scalar(_scope(select(func.count()).select_from(Patient), Patient, clinic_id))
    desde, _ = limites_utc(hoy.replace(day=1), hoy)
    nuevos = db.scalar(_scope(select(func.count()).select_from(Patient), Patient, clinic_id)
                       .where(Patient.created_at >= desde))
    return PatientsCardOut(total=total, new_this_month=nuevos)


def _controles(db: Session, clinic_id: int | None, hoy: date) -> ControlsCardOut:
    base = _scope(select(func.count()).select_from(PatientControl), PatientControl, clinic_id).where(
        PatientControl.status == "pendiente"
    )
    return ControlsCardOut(
        pending=db.scalar(base),
        overdue=db.scalar(base.where(PatientControl.due_date < hoy)),
        next_7_days=db.scalar(
            base.where(PatientControl.due_date >= hoy, PatientControl.due_date <= hoy + timedelta(days=7))
        ),
    )


def _mes_anterior_mismo_tramo(hoy: date) -> tuple[date, date]:
    """Del 1 del mes anterior al mismo dia (o al ultimo dia si ese mes es mas corto)."""
    fin_anterior = hoy.replace(day=1) - timedelta(days=1)
    return fin_anterior.replace(day=1), fin_anterior.replace(day=min(hoy.day, fin_anterior.day))


def _finanzas(db: Session, clinic_id: int | None, clinic: Clinic | None, hoy: date) -> FinanceCardOut:
    ini_mes = hoy.replace(day=1)
    ant_ini, ant_fin = _mes_anterior_mismo_tramo(hoy)
    mes = change(income_total(db, clinic_id, ini_mes, hoy), income_total(db, clinic_id, ant_ini, ant_fin))

    lunes = hoy - timedelta(days=hoy.weekday())
    dias_atencion = {int(d) for d in (clinic.working_days if clinic else "1,2,3,4,5,6").split(",") if d.strip()}
    dias = [lunes + timedelta(days=i) for i in range(7) if (i + 1) in dias_atencion]
    q = _scope(select(Payment.paid_on, func.sum(Payment.amount)), Payment, clinic_id).where(
        Payment.paid_on >= lunes, Payment.paid_on <= lunes + timedelta(days=6)
    ).group_by(Payment.paid_on)
    por_dia = {d: Decimal(v) for d, v in db.execute(q).all()}
    semana = [DayIncomeOut(date=d, label=DIAS_CORTOS[d.weekday()], income=por_dia.get(d, Decimal("0"))) for d in dias]

    abiertas_q = _scope(select(Invoice), Invoice, clinic_id).where(Invoice.status.in_(("pendiente", "parcial")))
    abiertas = db.scalars(abiertas_q).all()
    return FinanceCardOut(
        month_label=MESES[hoy.month - 1],
        month_income=mes,
        previous_month_label=MESES[ant_ini.month - 1],
        week=semana,
        week_total=sum(por_dia.values(), Decimal("0")),
        receivables=sum((i.balance for i in abiertas), Decimal("0")),
        open_invoices=len(abiertas),
    )


def resumen(db: Session, actor: User) -> DashboardOut:
    hoy = today_bogota()
    permisos = effective_permissions(db, actor)
    clinic_id = None if actor.role.name == "super_admin" else actor.clinic_id
    clinic = db.get(Clinic, clinic_id) if clinic_id else None
    # El odontologo ve su propia agenda; recepcion y admin, la de toda la clinica
    solo_mias = actor.role.name == "odontologo"
    citas, agenda = _agenda(db, clinic_id, actor.id if solo_mias else None, hoy)
    no_leidas = db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == actor.id, Notification.is_read.is_(False)
    ))
    return DashboardOut(
        date=hoy,
        greeting=_saludo(),
        user_name=actor.full_name,
        role=actor.role.name,
        clinic_name=clinic.name if clinic else None,
        scope="mis_citas" if solo_mias else "clinica",
        appointments_today=citas,
        agenda_today=agenda,
        patients=_pacientes(db, clinic_id, hoy),
        controls=_controles(db, clinic_id, hoy) if "controls.view" in permisos else None,
        finance=_finanzas(db, clinic_id, clinic, hoy) if "reports.view" in permisos else None,
        unread_notifications=no_leidas,
    )
