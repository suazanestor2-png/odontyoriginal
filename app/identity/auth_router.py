from fastapi import APIRouter, BackgroundTasks, Body, Depends, Request, Response, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_active_user, get_current_user
from app.core.rate_limit import limitar
from app.identity import service
from app.identity.models import User
from app.identity.schemas import (
    ChangePasswordIn,
    ForgotPasswordIn,
    LoginIn,
    MFABackupCodesOut,
    MFABackupStatusOut,
    MFACodeIn,
    MFALoginRequiredOut,
    MFASetupOut,
    MFAVerifyIn,
    RefreshIn,
    ResetPasswordIn,
    SelfUpdateIn,
    SessionOut,
    TokenOut,
    UserOut,
)

router = APIRouter(prefix="/auth", tags=["Autenticacion"])

# El registro publico (/auth/register) se elimino: las cuentas solo son para el personal
# de la clinica y las crea el admin desde /users. Los pacientes no tienen cuenta.


@router.post("/login", response_model=TokenOut | MFALoginRequiredOut,
             dependencies=[Depends(limitar("login", 10, 60))])
def login(data: LoginIn, response: Response, db: Session = Depends(get_db)):
    return service.iniciar_sesion(db, response, data)


@router.post("/mfa/verify", response_model=TokenOut, dependencies=[Depends(limitar("mfa_verify", 10, 60))])
def mfa_verify(data: MFAVerifyIn, response: Response, background: BackgroundTasks, db: Session = Depends(get_db)):
    """`code`: los 6 digitos de la app autenticadora o un codigo de respaldo (XXXXX-XXXXX)."""
    return service.verificar_mfa_login(db, response, data, background)


@router.post("/refresh", response_model=TokenOut, dependencies=[Depends(limitar("refresh", 30, 60))])
def refresh(
    request: Request,
    response: Response,
    data: RefreshIn | None = Body(default=None),
    db: Session = Depends(get_db),
):
    return service.renovar_sesion(db, request, response, data)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    request: Request,
    response: Response,
    data: RefreshIn | None = Body(default=None),
    db: Session = Depends(get_db),
):
    service.cerrar_sesion(db, request, response, data)


# /me se queda con get_current_user a proposito: el frontend puede consultarlo
# aunque deba cambiar la clave, y asi leer must_change_password.
@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return service.mi_perfil(db, user)


@router.patch("/me", response_model=UserOut)
def update_me(
    data: SelfUpdateIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
):
    """Cada usuario edita sus propios datos (nombre y telefono)."""
    return service.actualizar_mi_perfil(db, user, data)


@router.post("/forgot-password", dependencies=[Depends(limitar("forgot_password", 5, 900))])
def forgot_password(data: ForgotPasswordIn, db: Session = Depends(get_db)):
    return service.solicitar_recuperacion(db, data)


@router.post("/reset-password", dependencies=[Depends(limitar("reset_password", 10, 900))])
def reset_password(data: ResetPasswordIn, background: BackgroundTasks, db: Session = Depends(get_db)):
    return service.restablecer_contrasena(db, data, background)


# Los endpoints de MFA usan get_active_user (primero debe cambiar la clave temporal)
@router.post("/mfa/setup", response_model=MFASetupOut)
def mfa_setup(user: User = Depends(get_active_user), db: Session = Depends(get_db)):
    return service.configurar_mfa(db, user)


@router.post("/mfa/enable", response_model=MFABackupCodesOut)
def mfa_enable(
    data: MFACodeIn, background: BackgroundTasks,
    user: User = Depends(get_active_user), db: Session = Depends(get_db),
):
    """Activa el MFA y devuelve 8 codigos de respaldo. Se muestran UNA sola vez."""
    return service.activar_mfa(db, user, data, background)


@router.post("/mfa/disable")
def mfa_disable(
    data: MFACodeIn, background: BackgroundTasks,
    user: User = Depends(get_active_user), db: Session = Depends(get_db),
):
    """Se confirma con el codigo de la app o con un codigo de respaldo."""
    return service.desactivar_mfa(db, user, data, background)


@router.get("/mfa/backup-codes", response_model=MFABackupStatusOut)
def mfa_backup_status(user: User = Depends(get_active_user), db: Session = Depends(get_db)):
    """Cuantos codigos de respaldo le quedan (los codigos no se vuelven a mostrar)."""
    return service.estado_codigos_respaldo(db, user)


@router.post("/mfa/backup-codes", response_model=MFABackupCodesOut)
def mfa_backup_regenerate(
    data: MFACodeIn, background: BackgroundTasks,
    user: User = Depends(get_active_user), db: Session = Depends(get_db),
):
    """Genera 8 codigos nuevos (pide el codigo de la app). Los anteriores dejan de servir."""
    return service.regenerar_codigos_respaldo(db, user, data, background)


# ---------- Sesiones abiertas ----------

@router.get("/sessions", response_model=list[SessionOut])
def list_sessions(user: User = Depends(get_active_user), db: Session = Depends(get_db)):
    """Equipos donde la cuenta tiene la sesion abierta. `current` = este equipo."""
    return service.listar_sesiones(db, user)


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_session(session_id: str, user: User = Depends(get_active_user), db: Session = Depends(get_db)):
    """Cierra una sesion. Ese equipo queda fuera de inmediato (su token deja de servir)."""
    service.cerrar_sesion_por_id(db, user, session_id)


@router.post("/sessions/revoke-others")
def revoke_other_sessions(user: User = Depends(get_active_user), db: Session = Depends(get_db)):
    """Cierra todas las sesiones menos la de este equipo."""
    return service.cerrar_otras_sesiones(db, user)


# Unico endpoint permitido mientras must_change_password este activo (usa get_current_user)
@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    data: ChangePasswordIn,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service.cambiar_contrasena(db, user, data, background)
