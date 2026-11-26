from datetime import date

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.controls import service
from app.controls.schemas import ControlCreateIn, ControlOut, ControlUpdateIn
from app.core.database import get_db
from app.core.deps import require_permission
from app.identity.models import User

router = APIRouter(prefix="/controls", tags=["Controles"])


@router.post("", response_model=ControlOut, status_code=status.HTTP_201_CREATED)
def create_control(
    data: ControlCreateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("controls.create")),
):
    return service.create_control(data, db, actor)


@router.get("", response_model=list[ControlOut])
def list_controls(
    response: Response,
    patient_id: int | None = Query(None),
    status_filter: str | None = Query(None, alias="status", pattern=r"^(pendiente|agendado|cancelado)$"),
    from_date: date | None = Query(None, description="Controles con fecha desde (incluida)"),
    to_date: date | None = Query(None, description="Controles con fecha hasta (incluida)"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("controls.view")),
):
    items, total = service.list_controls(patient_id, status_filter, from_date, to_date, limit, offset, db, actor)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/{control_id}", response_model=ControlOut)
def get_control(
    control_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("controls.view")),
):
    return service.control_out(service.get_control_or_404(db, control_id, actor))


@router.patch("/{control_id}", response_model=ControlOut)
def update_control(
    control_id: int,
    data: ControlUpdateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("controls.edit")),
):
    return service.update_control(control_id, data, db, actor)
