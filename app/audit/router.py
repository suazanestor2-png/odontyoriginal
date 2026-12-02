from datetime import date

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.audit import service
from app.audit.schemas import AuditActionOut, AuditEventOut
from app.core.database import get_db
from app.core.deps import require_permission
from app.identity.models import User

router = APIRouter(prefix="/audit", tags=["Auditoria"])


def filtros(
    user_id: int | None = Query(None, description="Quien hizo la accion"),
    action: str | None = Query(None, max_length=60, description="Codigo exacto, ver GET /audit/actions"),
    category: str | None = Query(None, max_length=40, description="Sesion, Seguridad, Usuarios, Citas..."),
    entity_type: str | None = Query(None, max_length=40, description="patient, appointment, invoice, user..."),
    entity_id: int | None = Query(None, description="Id del registro afectado (con entity_type)"),
    clinic_id: int | None = Query(None, description="Solo super_admin: filtrar una clinica"),
    from_date: date | None = Query(None, description="Desde este dia (hora de Bogota)"),
    to_date: date | None = Query(None, description="Hasta este dia inclusive (hora de Bogota)"),
    q: str | None = Query(None, max_length=100, description="Busca en el detalle, nombre o correo del usuario e IP"),
) -> dict:
    return {
        "user_id": user_id, "action": action, "category": category, "entity_type": entity_type,
        "entity_id": entity_id, "clinic_id": clinic_id, "from_date": from_date, "to_date": to_date, "q": q,
    }


@router.get("/events", response_model=list[AuditEventOut])
def list_events(
    response: Response,
    f: dict = Depends(filtros),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("audit.view")),
):
    """Quien hizo que, sobre que registro, cuando (hora de Bogota) y desde que IP. Lo mas reciente primero.
    El admin solo ve su clinica; el super_admin ve todas."""
    items, total = service.listar_eventos(db, actor, limit, offset, **f)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/events/export")
def export_events(
    f: dict = Depends(filtros),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("audit.view")),
):
    """Descarga en CSV (abre en Excel) con los mismos filtros. Maximo 5000 filas. Queda registrado."""
    contenido, nombre = service.exportar_csv(db, actor, **f)
    return Response(
        content=contenido.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{nombre}"'},
    )


@router.get("/actions", response_model=list[AuditActionOut])
def list_actions(actor: User = Depends(require_permission("audit.view"))):
    """Catalogo de acciones con su nombre en espanol y categoria (para los filtros)."""
    return service.acciones()


@router.get("/categories", response_model=list[str])
def list_categories(actor: User = Depends(require_permission("audit.view"))):
    return service.categorias()
