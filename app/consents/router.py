
from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.consents import service
from app.consents.schemas import (
    ConsentCreateIn,
    ConsentOut,
    ConsentRevokeIn,
    ConsentStatusOut,
    PendingPatientOut,
    PolicyCreateIn,
    PolicyOut,
)
from app.core.database import get_db
from app.core.deps import require_permission
from app.identity.models import User

router = APIRouter(prefix="/consents", tags=["Consentimiento de datos"])


# ---------- Politica de tratamiento ----------

@router.get("/policies/current", response_model=PolicyOut)
def current_policy(
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("patients.view")),
):
    """Texto vigente que se le muestra al paciente para que lo autorice."""
    return service.current_policy(db, actor)


@router.get("/policies", response_model=list[PolicyOut])
def list_policies(
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("clinic.settings")),
):
    return service.list_policies(db, actor)


@router.post("/policies", response_model=PolicyOut, status_code=status.HTTP_201_CREATED)
def publish_policy(
    data: PolicyCreateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("clinic.settings")),
):
    """Publica una version nueva de la politica. Las anteriores se conservan (son prueba de lo que se acepto)."""
    return service.publish_policy(data, db, actor)


# ---------- Autorizaciones de los pacientes ----------

@router.post("", response_model=ConsentOut, status_code=status.HTTP_201_CREATED)
def register_consent(
    data: ConsentCreateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("consents.manage")),
):
    """Registra que el paciente (o su acudiente) autorizo la politica vigente."""
    return service.register_consent(data, db, actor)


@router.get("/pending", response_model=list[PendingPatientOut])
def pending_consents(
    response: Response,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("consents.manage")),
):
    """Pacientes sin autorizacion valida o que autorizaron una version anterior de la politica."""
    pendientes = service.pending_consents(db, actor)
    response.headers["X-Total-Count"] = str(len(pendientes))
    return pendientes[offset:offset + limit]


@router.get("/patients/{patient_id}", response_model=ConsentStatusOut)
def consent_status(
    patient_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("patients.view")),
):
    """Si el paciente tiene autorizacion vigente (el frontend lo usa para mostrar un aviso)."""
    return service.consent_status(patient_id, db, actor)


@router.get("/patients/{patient_id}/history", response_model=list[ConsentOut])
def consent_history(
    patient_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("consents.manage")),
):
    return service.consent_history(patient_id, db, actor)


@router.post("/{consent_id}/revoke", response_model=ConsentOut)
def revoke_consent(
    consent_id: int,
    data: ConsentRevokeIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("consents.manage")),
):
    """
    El paciente retira su autorizacion (derecho del titular, Ley 1581). La historia clinica NO se
    borra: la clinica tiene el deber legal de conservarla.
    """
    return service.revoke_consent(consent_id, data, db, actor)
