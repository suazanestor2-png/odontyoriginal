from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.billing import service
from app.billing.schemas import BillingSettingsOut, BillingSettingsUpdateIn
from app.core.database import get_db
from app.core.deps import require_permission
from app.identity.models import User

router = APIRouter(prefix="/billing/settings", tags=["Facturacion"])


@router.get("", response_model=BillingSettingsOut)
def get_billing_settings(
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("billing.view")),
):
    return service.get_billing_settings(db, actor)


@router.patch("", response_model=BillingSettingsOut)
def update_billing_settings(
    data: BillingSettingsUpdateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_permission("billing.settings")),
):
    return service.update_billing_settings(data, db, actor)
