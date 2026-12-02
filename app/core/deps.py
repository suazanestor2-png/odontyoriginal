import secrets

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import decode_token
from app.identity.models import User

bearer = HTTPBearer(auto_error=False)

METODOS_SEGUROS = {"GET", "HEAD", "OPTIONS"}


def get_current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    from app.identity.cookies import ACCESS_COOKIE, CSRF_COOKIE, CSRF_HEADER

    if creds is not None:
        # Header Authorization: Bearer (Postman, apps) -> no aplica CSRF
        token = creds.credentials
    else:
        # Sesion en cookie: el navegador la manda solo, por eso se exige el token CSRF al modificar datos
        token = request.cookies.get(ACCESS_COOKIE)
        if not token:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "No has iniciado sesion",
                                headers={"WWW-Authenticate": "Bearer"})
        if request.method not in METODOS_SEGUROS:
            esperado = request.cookies.get(CSRF_COOKIE) or ""
            recibido = request.headers.get(CSRF_HEADER) or ""
            if not esperado or not secrets.compare_digest(esperado, recibido):
                raise HTTPException(status.HTTP_403_FORBIDDEN, detail={
                    "code": "CSRF_INVALID",
                    "message": "Falta o no coincide el header X-CSRF-Token",
                })

    payload = decode_token(token, "access")
    user = db.get(User, int(payload["sub"]))
    if not user or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Usuario no autorizado")
    # La sesion pudo cerrarse desde otro equipo (o al cambiar la clave): el token deja de servir ya,
    # sin esperar a que venza. Los tokens emitidos antes de existir "sid" se aceptan hasta que venzan.
    sid = payload.get("sid")
    if sid is not None:
        from app.identity.tokens import sesion_activa

        if not sesion_activa(db, user.id, sid):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "La sesion fue cerrada",
                                headers={"WWW-Authenticate": "Bearer"})
    db.info["user_id"] = user.id
    db.info["session_id"] = sid
    return user


def get_active_user(user: User = Depends(get_current_user)) -> User:
    # Mientras deba cambiar la clave temporal, solo puede usar /auth/change-password
    if user.must_change_password:
        raise HTTPException(
            status_code=403,
            detail={"code": "PASSWORD_CHANGE_REQUIRED", "message": "Debes cambiar tu contraseña"},
        )
    return user


METODOS_LECTURA = {"GET", "HEAD", "OPTIONS"}


def require_permission(code: str):
    def checker(
        request: Request,
        user: User = Depends(get_active_user),
        db: Session = Depends(get_db),
    ) -> User:
        from app.identity.permissions import effective_permissions  # import aqui para evitar ciclos
        user_permissions = effective_permissions(db, user)
        if code not in user_permissions:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "No tienes permisos para esta accion")
        # Suscripcion vencida (despues de los dias de gracia): la clinica queda en solo lectura
        if request.method not in METODOS_LECTURA and user.role.name != "super_admin":
            from app.subscriptions.service import is_read_only  # import aqui para evitar ciclos
            if is_read_only(db, user.clinic_id):
                raise HTTPException(
                    status.HTTP_402_PAYMENT_REQUIRED,
                    detail={
                        "code": "SUBSCRIPTION_READ_ONLY",
                        "message": "La suscripcion de la clinica vencio: solo puedes consultar hasta que se renueve",
                    },
                )
        return user

    return checker
