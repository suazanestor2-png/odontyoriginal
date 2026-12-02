from sqlalchemy import exists, select, update
from sqlalchemy.orm import Session

from app.core.mixins import utcnow
from app.identity.models import RefreshToken


def revoke_all_refresh_tokens(db: Session, user_id: int, except_session: str | None = None) -> int:
    """Cierra todas las sesiones del usuario (o todas menos una). Devuelve cuantos tokens revoco."""
    query = update(RefreshToken).where(RefreshToken.user_id == user_id, RefreshToken.revoked.is_(False))
    if except_session:
        query = query.where(
            (RefreshToken.session_id.is_(None)) | (RefreshToken.session_id != except_session)
        )
    return db.execute(query.values(revoked=True)).rowcount or 0


def sesion_activa(db: Session, user_id: int, session_id: str) -> bool:
    """La sesion sigue abierta si tiene un refresh token sin revocar y sin vencer."""
    return bool(db.scalar(select(exists().where(
        RefreshToken.user_id == user_id,
        RefreshToken.session_id == session_id,
        RefreshToken.revoked.is_(False),
        RefreshToken.expires_at > utcnow(),
    ))))
