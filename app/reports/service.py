from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.appointments.models import Appointment
from app.billing.models import Expense, Invoice, Payment
from app.core.dates import limites_utc, today_bogota
from app.identity.models import User
from app.patients.models import Patient
from app.reports.schemas import (
    AppointmentsReportOut,
    CategoryTotal,
    Change,
    CompareBlock,
    DentistActivity,
    FinanceCompareOut,
    FinanceSeriesOut,
    FinanceSummaryOut,
    MethodTotal,
    Payables,
    Period,
    Receivables,
    SeriesPoint,
)

CERO = Decimal("0")


def change(current: Decimal | int, previous: Decimal | int) -> Change:
    current, previous = Decimal(current), Decimal(previous)
    diff = current - previous
    percent = None if previous == 0 else round(float(diff / abs(previous) * 100), 1)
    trend = "subio" if diff > 0 else "bajo" if diff < 0 else "igual"
    return Change(current=current, previous=previous, difference=diff, percent=percent, trend=trend)


def previous_range(start: date, end: date) -> tuple[date, date]:
    """Periodo inmediatamente anterior, de la misma cantidad de dias."""
    dias = (end - start).days + 1
    return start - timedelta(days=dias), start - timedelta(days=1)


def _scope(query, model, clinic_id: int | None):
    return query.where(model.clinic_id == clinic_id) if clinic_id is not None else query


def income_total(db: Session, clinic_id: int | None, start: date, end: date) -> Decimal:
    q = select(func.coalesce(func.sum(Payment.amount), 0)).where(Payment.paid_on >= start, Payment.paid_on <= end)
    return Decimal(db.scalar(_scope(q, Payment, clinic_id)))


def expenses_total(db: Session, clinic_id: int | None, start: date, end: date) -> Decimal:
    q = select(func.coalesce(func.sum(Expense.amount), 0)).where(
        Expense.status == "pagado", Expense.paid_on >= start, Expense.paid_on <= end
    )
    return Decimal(db.scalar(_scope(q, Expense, clinic_id)))


def invoiced_total(db: Session, clinic_id: int | None, start: date, end: date) -> Decimal:
    q = select(func.coalesce(func.sum(Invoice.total), 0)).where(
        Invoice.status != "anulada", Invoice.issue_date >= start, Invoice.issue_date <= end
    )
    return Decimal(db.scalar(_scope(q, Invoice, clinic_id)))


def daily_income(db: Session, clinic_id: int | None, start: date, end: date) -> dict[date, Decimal]:
    q = select(Payment.paid_on, func.sum(Payment.amount)).where(Payment.paid_on >= start, Payment.paid_on <= end)
    q = _scope(q, Payment, clinic_id).group_by(Payment.paid_on)
    return {d: Decimal(v) for d, v in db.execute(q).all()}


def daily_expenses(db: Session, clinic_id: int | None, start: date, end: date) -> dict[date, Decimal]:
    q = select(Expense.paid_on, func.sum(Expense.amount)).where(
        Expense.status == "pagado", Expense.paid_on >= start, Expense.paid_on <= end
    )
    q = _scope(q, Expense, clinic_id).group_by(Expense.paid_on)
    return {d: Decimal(v) for d, v in db.execute(q).all()}


def profit_message(profit: Change, unidad: str = "periodo") -> str:
    if profit.trend == "igual":
        return f"La ganancia de este {unidad} es igual a la del {unidad} anterior."
    mas_menos = "mas" if profit.trend == "subio" else "menos"
    detalle = f" ({profit.percent:+.1f}%)" if profit.percent is not None else ""
    return f"Este {unidad} hubo {mas_menos} ganancia que el {unidad} anterior{detalle}."


# ---------- Agrupacion por dia / semana / mes ----------

MESES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


def bucket_start(d: date, group_by: str) -> date:
    if group_by == "day":
        return d
    if group_by == "week":
        return d - timedelta(days=d.weekday())  # lunes
    return d.replace(day=1)


def next_bucket(start: date, group_by: str) -> date:
    if group_by == "day":
        return start + timedelta(days=1)
    if group_by == "week":
        return start + timedelta(days=7)
    return (start.replace(day=28) + timedelta(days=4)).replace(day=1)


def bucket_label(start: date, group_by: str) -> str:
    if group_by == "day":
        return start.strftime("%d/%m/%Y")
    if group_by == "week":
        return f"Semana del {start.strftime('%d/%m/%Y')}"
    return f"{MESES[start.month - 1]} {start.year}"


def build_buckets(start: date, end: date, group_by: str) -> list[tuple[date, date]]:
    buckets = []
    actual = bucket_start(start, group_by)
    while actual <= end:
        siguiente = next_bucket(actual, group_by)
        buckets.append((actual, siguiente - timedelta(days=1)))
        actual = siguiente
    return buckets


def sum_by_bucket(daily: dict[date, Decimal], buckets: list[tuple[date, date]]) -> list[Decimal]:
    totales = defaultdict(lambda: CERO)
    for dia, valor in daily.items():
        for i, (ini, fin) in enumerate(buckets):
            if ini <= dia <= fin:
                totales[i] += valor
                break
    return [totales[i] for i in range(len(buckets))]


MAX_DIAS = 366 * 3


def _clinic(actor: User) -> int | None:
    """El super_admin ve el consolidado de todas las clinicas; los demas, solo la suya."""
    return None if actor.role.name == "super_admin" else actor.clinic_id


def _rango(from_date: date | None, to_date: date | None) -> tuple[date, date]:
    """Por defecto: el mes actual hasta hoy."""
    hoy = today_bogota()
    end = to_date or hoy
    start = from_date or end.replace(day=1)
    if start > end:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "from_date no puede ser posterior a to_date")
    if (end - start).days > MAX_DIAS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "El rango maximo es de 3 anios")
    return start, end


def _scope(query, model, clinic_id):
    return query.where(model.clinic_id == clinic_id) if clinic_id is not None else query


def _bloque(db: Session, clinic_id, start: date, end: date, prev_start: date, prev_end: date, unidad: str) -> CompareBlock:
    ing = change(income_total(db, clinic_id, start, end), income_total(db, clinic_id, prev_start, prev_end))
    gas = change(expenses_total(db, clinic_id, start, end), expenses_total(db, clinic_id, prev_start, prev_end))
    gan = change(ing.current - gas.current, ing.previous - gas.previous)
    return CompareBlock(
        period=Period(from_date=start, to_date=end),
        previous_period=Period(from_date=prev_start, to_date=prev_end),
        income=ing, expenses=gas, profit=gan, message=profit_message(gan, unidad),
    )


def finance_summary(from_date: date | None, to_date: date | None, db: Session, actor: User):
    """Tarjetas del dashboard: ingresos, gastos, ganancia y pendientes, comparados con el periodo anterior."""
    clinic_id = _clinic(actor)
    start, end = _rango(from_date, to_date)
    prev_start, prev_end = previous_range(start, end)
    bloque = _bloque(db, clinic_id, start, end, prev_start, prev_end, "periodo")
    facturado = change(invoiced_total(db, clinic_id, start, end), invoiced_total(db, clinic_id, prev_start, prev_end))

    hoy = today_bogota()
    abiertas = _scope(select(Invoice).where(Invoice.status.in_(("pendiente", "parcial"))), Invoice, clinic_id)
    abiertas = db.scalars(abiertas).all()
    pendientes_gasto = db.execute(_scope(
        select(func.coalesce(func.sum(Expense.amount), 0), func.count()).where(Expense.status == "pendiente"),
        Expense, clinic_id,
    )).one()

    return FinanceSummaryOut(
        period=bloque.period,
        previous_period=bloque.previous_period,
        income=bloque.income,
        expenses=bloque.expenses,
        profit=bloque.profit,
        invoiced=facturado,
        receivables=Receivables(
            total=sum((i.balance for i in abiertas), CERO),
            overdue=sum((i.balance for i in abiertas if i.due_date < hoy), CERO),
            open_invoices=len(abiertas),
        ),
        payables=Payables(total=Decimal(pendientes_gasto[0]), pending_expenses=pendientes_gasto[1]),
        message=bloque.message,
    )


def finance_series(group_by: str, from_date: date | None, to_date: date | None, db: Session, actor: User):
    """
    Datos para las graficas: ingresos, gastos y ganancia por dia, semana o mes, y cada punto
    comparado con el anterior. Por defecto: 30 dias, 12 semanas o 12 meses hasta hoy.
    """
    clinic_id = _clinic(actor)
    end = to_date or today_bogota()
    if from_date:
        start = from_date
    elif group_by == "day":
        start = end - timedelta(days=29)
    elif group_by == "week":
        start = end - timedelta(weeks=11)
    else:
        start = (end.replace(day=1) - timedelta(days=330)).replace(day=1)
    start, end = _rango(start, end)

    buckets = build_buckets(start, end, group_by)
    if len(buckets) > 400:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Demasiados puntos: usa un rango menor o agrupa por semana/mes")

    # Se incluye un periodo extra antes del primero para poder comparar el primer punto
    previo = build_buckets(buckets[0][0] - timedelta(days=1), buckets[0][0] - timedelta(days=1), group_by)
    todos = previo + buckets
    ingresos = sum_by_bucket(daily_income(db, clinic_id, todos[0][0], todos[-1][1]), todos)
    gastos = sum_by_bucket(daily_expenses(db, clinic_id, todos[0][0], todos[-1][1]), todos)
    ganancias = [i - g for i, g in zip(ingresos, gastos, strict=True)]

    puntos = []
    for idx in range(1, len(todos)):
        ini, fin = todos[idx]
        puntos.append(SeriesPoint(
            label=bucket_label(ini, group_by),
            from_date=ini,
            to_date=min(fin, end),
            income=ingresos[idx],
            expenses=gastos[idx],
            profit=ganancias[idx],
            profit_vs_previous=change(ganancias[idx], ganancias[idx - 1]),
        ))

    con_movimiento = [p for p in puntos if p.income or p.expenses]
    best = max(con_movimiento, key=lambda p: p.profit).label if con_movimiento else None
    worst = min(con_movimiento, key=lambda p: p.profit).label if con_movimiento else None
    return FinanceSeriesOut(group_by=group_by, points=puntos, best=best, worst=worst)


def finance_compare(reference_date: date | None, db: Session, actor: User):
    """
    Hoy vs ayer, esta semana vs la anterior y este mes vs el anterior. Para la semana y el
    mes en curso se compara contra la misma cantidad de dias del periodo anterior (justo).
    """
    clinic_id = _clinic(actor)
    ref = reference_date or today_bogota()

    dia = _bloque(db, clinic_id, ref, ref, ref - timedelta(days=1), ref - timedelta(days=1), "dia")

    lunes = ref - timedelta(days=ref.weekday())
    transcurridos = (ref - lunes).days
    semana = _bloque(db, clinic_id, lunes, ref, lunes - timedelta(days=7),
                     lunes - timedelta(days=7) + timedelta(days=transcurridos), "semana")

    inicio_mes = ref.replace(day=1)
    fin_mes_ant = inicio_mes - timedelta(days=1)
    inicio_mes_ant = fin_mes_ant.replace(day=1)
    hasta_ant = min(inicio_mes_ant.replace(day=min(ref.day, fin_mes_ant.day)), fin_mes_ant)
    mes = _bloque(db, clinic_id, inicio_mes, ref, inicio_mes_ant, hasta_ant, "mes")

    return FinanceCompareOut(day=dia, week=semana, month=mes)


def payment_methods(from_date: date | None, to_date: date | None, db: Session, actor: User):
    clinic_id = _clinic(actor)
    start, end = _rango(from_date, to_date)
    q = select(Payment.method, func.sum(Payment.amount), func.count()).where(
        Payment.paid_on >= start, Payment.paid_on <= end
    )
    filas = db.execute(_scope(q, Payment, clinic_id).group_by(Payment.method)).all()
    total = sum((Decimal(f[1]) for f in filas), CERO)
    salida = [
        MethodTotal(method=m, total=Decimal(t), count=c, percent=round(float(Decimal(t) / total * 100), 1) if total else 0.0)
        for m, t, c in filas
    ]
    return sorted(salida, key=lambda x: x.total, reverse=True)


def expenses_by_category(from_date: date | None, to_date: date | None, db: Session, actor: User):
    clinic_id = _clinic(actor)
    start, end = _rango(from_date, to_date)
    q = select(Expense.category, func.sum(Expense.amount), func.count()).where(
        Expense.status == "pagado", Expense.paid_on >= start, Expense.paid_on <= end
    )
    filas = db.execute(_scope(q, Expense, clinic_id).group_by(Expense.category)).all()
    total = sum((Decimal(f[1]) for f in filas), CERO)
    salida = [
        CategoryTotal(category=c, total=Decimal(t), count=n, percent=round(float(Decimal(t) / total * 100), 1) if total else 0.0)
        for c, t, n in filas
    ]
    return sorted(salida, key=lambda x: x.total, reverse=True)


def appointments_report(from_date: date | None, to_date: date | None, db: Session, actor: User):
    """Citas por estado, cancelaciones, inasistencias y pacientes nuevos en el periodo."""
    clinic_id = _clinic(actor)
    start, end = _rango(from_date, to_date)
    prev_start, prev_end = previous_range(start, end)

    def por_estado(ini, fin) -> dict[str, int]:
        q = select(Appointment.status, func.count()).where(
            Appointment.scheduled_date >= ini, Appointment.scheduled_date <= fin
        )
        return dict(db.execute(_scope(q, Appointment, clinic_id).group_by(Appointment.status)).all())

    def nuevos(ini, fin) -> int:
        desde, hasta = limites_utc(ini, fin)  # created_at esta en UTC; el periodo en dias de Colombia
        q = select(func.count()).select_from(Patient).where(Patient.created_at >= desde, Patient.created_at < hasta)
        return db.scalar(_scope(q, Patient, clinic_id))

    actual, anterior = por_estado(start, end), por_estado(prev_start, prev_end)
    total = sum(actual.values())
    atendidos_q = select(func.count(func.distinct(Appointment.patient_id))).where(
        Appointment.status == "atendida", Appointment.scheduled_date >= start, Appointment.scheduled_date <= end
    )
    return AppointmentsReportOut(
        period=Period(from_date=start, to_date=end),
        total=change(total, sum(anterior.values())),
        attended=change(actual.get("atendida", 0), anterior.get("atendida", 0)),
        by_status={s: actual.get(s, 0) for s in ("programada", "confirmada", "atendida", "cancelada", "no_asistio")},
        cancellation_rate=round(actual.get("cancelada", 0) / total * 100, 1) if total else 0.0,
        no_show_rate=round(actual.get("no_asistio", 0) / total * 100, 1) if total else 0.0,
        new_patients=change(nuevos(start, end), nuevos(prev_start, prev_end)),
        patients_attended=db.scalar(_scope(atendidos_q, Appointment, clinic_id)),
    )


def dentists_activity(from_date: date | None, to_date: date | None, db: Session, actor: User):
    """Citas, atenciones y dinero facturado/cobrado por cada odontologo."""
    clinic_id = _clinic(actor)
    start, end = _rango(from_date, to_date)

    citas_q = select(Appointment.dentist_id, Appointment.status, func.count()).where(
        Appointment.scheduled_date >= start, Appointment.scheduled_date <= end
    )
    citas = db.execute(_scope(citas_q, Appointment, clinic_id).group_by(Appointment.dentist_id, Appointment.status)).all()

    fact_q = select(Appointment.dentist_id, func.sum(Invoice.total)).join(
        Appointment, Invoice.appointment_id == Appointment.id
    ).where(Invoice.status != "anulada", Invoice.issue_date >= start, Invoice.issue_date <= end)
    facturado = dict(db.execute(_scope(fact_q, Invoice, clinic_id).group_by(Appointment.dentist_id)).all())

    cob_q = select(Appointment.dentist_id, func.sum(Payment.amount)).join(
        Invoice, Payment.invoice_id == Invoice.id
    ).join(Appointment, Invoice.appointment_id == Appointment.id).where(
        Payment.paid_on >= start, Payment.paid_on <= end
    )
    cobrado = dict(db.execute(_scope(cob_q, Payment, clinic_id).group_by(Appointment.dentist_id)).all())

    por_odontologo: dict[int, dict[str, int]] = {}
    for dentist_id, estado, n in citas:
        por_odontologo.setdefault(dentist_id, {})[estado] = n
    for dentist_id in list(facturado) + list(cobrado):
        por_odontologo.setdefault(dentist_id, {})

    salida = []
    for dentist_id, estados in por_odontologo.items():
        dentist = db.get(User, dentist_id)
        salida.append(DentistActivity(
            dentist_id=dentist_id,
            dentist_name=dentist.full_name if dentist else "",
            appointments=sum(estados.values()),
            attended=estados.get("atendida", 0),
            cancelled=estados.get("cancelada", 0),
            no_show=estados.get("no_asistio", 0),
            invoiced=Decimal(facturado.get(dentist_id) or 0),
            collected=Decimal(cobrado.get(dentist_id) or 0),
        ))
    return sorted(salida, key=lambda x: x.collected, reverse=True)
