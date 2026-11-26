from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import require_permission
from app.identity.models import User
from app.reports import service
from app.reports.schemas import (
    AppointmentsReportOut,
    CategoryTotal,
    DentistActivity,
    FinanceCompareOut,
    FinanceSeriesOut,
    FinanceSummaryOut,
    MethodTotal,
)

router = APIRouter(prefix="/reports", tags=["Reportes"])


@router.get("/finance/summary", response_model=FinanceSummaryOut)
def finance_summary(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("reports.view")),
):
    """Tarjetas del dashboard: ingresos, gastos, ganancia y pendientes, comparados con el periodo anterior."""
    return service.finance_summary(from_date, to_date, db, actor)


@router.get("/finance/series", response_model=FinanceSeriesOut)
def finance_series(
    group_by: str = Query("month", pattern=r"^(day|week|month)$"),
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("reports.view")),
):
    """
    Datos para las graficas: ingresos, gastos y ganancia por dia, semana o mes, y cada punto
    comparado con el anterior. Por defecto: 30 dias, 12 semanas o 12 meses hasta hoy.
    """
    return service.finance_series(group_by, from_date, to_date, db, actor)


@router.get("/finance/compare", response_model=FinanceCompareOut)
def finance_compare(
    reference_date: date | None = Query(None, description="Por defecto hoy"),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("reports.view")),
):
    """
    Hoy vs ayer, esta semana vs la anterior y este mes vs el anterior. Para la semana y el
    mes en curso se compara contra la misma cantidad de dias del periodo anterior (justo).
    """
    return service.finance_compare(reference_date, db, actor)


@router.get("/finance/payment-methods", response_model=list[MethodTotal])
def payment_methods(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("reports.view")),
):
    return service.payment_methods(from_date, to_date, db, actor)


@router.get("/finance/expenses-by-category", response_model=list[CategoryTotal])
def expenses_by_category(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("reports.view")),
):
    return service.expenses_by_category(from_date, to_date, db, actor)


@router.get("/appointments", response_model=AppointmentsReportOut)
def appointments_report(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("reports.view")),
):
    """Citas por estado, cancelaciones, inasistencias y pacientes nuevos en el periodo."""
    return service.appointments_report(from_date, to_date, db, actor)


@router.get("/dentists", response_model=list[DentistActivity])
def dentists_activity(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("reports.view")),
):
    """Citas, atenciones y dinero facturado/cobrado por cada odontologo."""
    return service.dentists_activity(from_date, to_date, db, actor)
