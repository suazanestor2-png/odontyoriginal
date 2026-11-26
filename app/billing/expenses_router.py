from datetime import date

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.billing import service
from app.billing.schemas import ExpenseCreateIn, ExpenseOut, ExpensePayIn, ExpenseVoidIn
from app.core.database import get_db
from app.core.deps import require_permission
from app.identity.models import User

router = APIRouter(prefix="/expenses", tags=["Gastos"])


@router.post("", response_model=ExpenseOut, status_code=status.HTTP_201_CREATED)
def create_expense(
    data: ExpenseCreateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("expenses.manage")),
):
    return service.create_expense(data, db, actor)


@router.get("", response_model=list[ExpenseOut])
def list_expenses(
    response: Response,
    status_filter: str | None = Query(None, alias="status", pattern=r"^(pendiente|pagado|anulado)$"),
    category: str | None = Query(None),
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("expenses.manage")),
):
    items, total = service.list_expenses(status_filter, category, from_date, to_date, limit, offset, db, actor)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/{expense_id}", response_model=ExpenseOut)
def get_expense(
    expense_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("expenses.manage")),
):
    return service.get_expense(db, expense_id, actor)


@router.post("/{expense_id}/pay", response_model=ExpenseOut)
def pay_expense(
    expense_id: int,
    data: ExpensePayIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("expenses.manage")),
):
    return service.pay_expense(expense_id, data, db, actor)


@router.post("/{expense_id}/void", response_model=ExpenseOut)
def void_expense(
    expense_id: int,
    data: ExpenseVoidIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("expenses.manage")),
):
    """Anula un gasto registrado por error (no se borra, queda en el historial)."""
    return service.void_expense(expense_id, data, db, actor)
