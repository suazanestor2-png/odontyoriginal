from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_active_user
from app.dashboard import service
from app.dashboard.schemas import DashboardOut
from app.identity.models import User

router = APIRouter(prefix="/dashboard", tags=["Inicio"])


@router.get("", response_model=DashboardOut)
def get_dashboard(db: Session = Depends(get_db), actor: User = Depends(get_active_user)):
    """
    Resumen del dia para la pantalla de inicio, en una sola peticion (fechas en hora de Colombia).

    - El odontologo ve solo sus citas; admin y recepcion, las de toda la clinica.
    - `finance` solo viene con el permiso reports.view y `controls` con controls.view; si no, son null.
    """
    return service.resumen(db, actor)
