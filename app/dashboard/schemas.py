from datetime import date, time
from decimal import Decimal

from pydantic import BaseModel

from app.reports.schemas import Change


class AgendaItemOut(BaseModel):
    id: int
    start_time: time
    end_time: time
    patient_id: int
    patient_name: str
    patient_initials: str
    reason: str | None
    dentist_id: int
    dentist_name: str
    status: str


class AppointmentsTodayOut(BaseModel):
    total: int
    pending_confirmation: int  # programadas que aun no se confirman
    by_status: dict[str, int]
    dentists: int  # cuantos profesionales atienden hoy


class PatientsCardOut(BaseModel):
    total: int
    new_this_month: int


class ControlsCardOut(BaseModel):
    pending: int  # controles pendientes en total
    overdue: int  # ya vencidos (la fecha paso y no han vuelto)
    next_7_days: int


class DayIncomeOut(BaseModel):
    date: date
    label: str  # "Lun", "Mar"...
    income: Decimal


class FinanceCardOut(BaseModel):
    month_label: str  # "diciembre"
    month_income: Change  # del 1 del mes a hoy vs. el mismo tramo del mes anterior
    previous_month_label: str
    week: list[DayIncomeOut]  # dias de atencion de esta semana
    week_total: Decimal
    receivables: Decimal  # saldo de facturas pendientes o con abono
    open_invoices: int


class DashboardOut(BaseModel):
    date: date  # hoy en Colombia
    greeting: str  # "Buenos días", "Buenas tardes" o "Buenas noches"
    user_name: str
    role: str
    clinic_name: str | None
    scope: str  # "clinica" o "mis_citas" (el odontologo ve solo su agenda)
    appointments_today: AppointmentsTodayOut
    agenda_today: list[AgendaItemOut]
    patients: PatientsCardOut
    controls: ControlsCardOut | None  # None si no tiene permiso controls.view
    finance: FinanceCardOut | None  # None si no tiene permiso reports.view
    unread_notifications: int
