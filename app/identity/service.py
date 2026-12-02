"""Logica de negocio de identidad: autenticacion, MFA, usuarios del personal y permisos.

Los routers (auth_router, users_router, permissions_router) solo reciben la peticion,
validan el permiso y llaman a estas funciones.
"""
import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import BackgroundTasks, HTTPException, Request, Response, status
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.clinics.models import Clinic
from app.core.config import settings
from app.core.mixins import utcnow
from app.core.security import (
    create_token,
    decode_token,
    decrypt_mfa_secret,
    encrypt_mfa_secret,
    generate_mfa_secret,
    generate_otp_code,
    generate_temp_password,
    get_totp_uri,
    hash_otp_code,
    hash_password,
    verify_mfa_code,
    verify_password,
)
from app.core.validators import _telefono
from app.email_service import send_email, send_security_alert_email, send_welcome_email
from app.identity.audit import log_event
from app.identity.cookies import REFRESH_COOKIE, clear_auth_cookies, set_auth_cookies
from app.identity.models import (
    MfaBackupCode,
    PasswordResetOtp,
    Permission,
    RefreshToken,
    Role,
    User,
    UserPermissionOverride,
)
from app.identity.permissions import (
    DELEGABLE,
    ROLES_PERSONALIZABLES,
    effective_permissions,
    overrides,
    role_permissions,
)
from app.identity.schemas import (
    ActiveChangeIn,
    ChangePasswordIn,
    ForgotPasswordIn,
    LoginIn,
    MFACodeIn,
    MFALoginRequiredOut,
    MFASetupOut,
    MFAVerifyIn,
    PermissionCatalogOut,
    RefreshIn,
    ResetPasswordIn,
    RoleChangeIn,
    SelfUpdateIn,
    TokenOut,
    UserCreateIn,
    UserOut,
    UserPermissionsOut,
    UserPermissionsUpdateIn,
    UserUpdateIn,
)
from app.identity.tokens import revoke_all_refresh_tokens

INVALID = HTTPException(status.HTTP_401_UNAUTHORIZED, "Credenciales invalidas")

# Roles que un admin (no super_admin) tiene permitido tocar y asignar
ADMIN_ALLOWED_ROLES = {"odontologo", "recepcionista"}


# ======================================================================
# Comunes
# ======================================================================

def to_user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        document_number=user.document_number,
        full_name=user.full_name,
        role_name=user.role.name,
        is_active=user.is_active,
        phone_number=user.phone_number,
        must_change_password=user.must_change_password,
        professional_registry=user.professional_registry,
    )


def issue_tokens(
    db: Session, user: User, response: Response,
    session_id: str | None = None, started_at: datetime | None = None,
) -> TokenOut:
    """Emite el par de tokens. Un login nuevo abre una sesion; /auth/refresh la continua (mismo session_id)."""
    session_id = session_id or str(uuid.uuid4())
    access, _, access_exp = create_token(
        user.id, "access", timedelta(minutes=settings.ACCESS_TOKEN_MINUTES), extra={"sid": session_id},
    )
    refresh, jti, exp = create_token(
        user.id, "refresh", timedelta(days=settings.REFRESH_TOKEN_DAYS), extra={"sid": session_id},
    )
    db.add(RefreshToken(
        jti=jti, user_id=user.id, expires_at=exp,
        session_id=session_id, session_started_at=started_at or utcnow(),
        ip_address=db.info.get("ip"), user_agent=db.info.get("user_agent"),
    ))
    db.commit()
    set_auth_cookies(response, access, access_exp, refresh, exp)
    en_body = settings.AUTH_TOKENS_IN_BODY
    return TokenOut(
        access_token=access if en_body else None,
        refresh_token=refresh if en_body else None,
        must_change_password=user.must_change_password,
    )


# ======================================================================
# Autenticacion
# ======================================================================

def iniciar_sesion(db: Session, response: Response, data: LoginIn) -> TokenOut | MFALoginRequiredOut:
    user = db.scalar(select(User).where(User.email == data.email.lower()))

    if not user:
        log_event(db, "LOGIN_FAILED", detail=f"email={data.email} (no existe)")
        raise INVALID

    now = datetime.now(UTC).replace(tzinfo=None)
    if user.locked_until and user.locked_until > now:
        log_event(db, "LOGIN_BLOCKED", user.id)
        raise HTTPException(status.HTTP_423_LOCKED, "Cuenta bloqueada temporalmente, intenta mas tarde")

    if not verify_password(data.password, user.hashed_password):
        user.failed_attempts += 1
        if user.failed_attempts >= settings.MAX_FAILED_ATTEMPTS:
            user.locked_until = now + timedelta(minutes=settings.LOCK_MINUTES)
            user.failed_attempts = 0
            log_event(db, "ACCOUNT_LOCKED", user.id)
        db.commit()
        log_event(db, "LOGIN_FAILED", user.id, "clave incorrecta")
        raise INVALID

    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Cuenta desactivada")

    # super_admin no pertenece a ninguna clinica, se salta esta validacion
    if user.clinic_id is not None and user.role.name != "super_admin":
        clinic = db.get(Clinic, user.clinic_id)
        if not clinic or clinic.status != "active":
            log_event(db, "LOGIN_CLINIC_NOT_ACTIVE", user.id, f"clinic={user.clinic_id} status={clinic.status if clinic else 'N/A'}")
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Tu clinica aun no ha sido aprobada. Te notificaremos por correo cuando este activa.",
            )

    user.failed_attempts = 0
    db.commit()

    if user.mfa_enabled:
        mfa_token, _, _ = create_token(user.id, "mfa", timedelta(minutes=settings.MFA_TOKEN_MINUTES))
        log_event(db, "LOGIN_MFA_REQUIRED", user.id)
        return MFALoginRequiredOut(mfa_token=mfa_token)

    log_event(db, "LOGIN_SUCCESS", user.id)
    return issue_tokens(db, user, response)


def verificar_mfa_login(
    db: Session, response: Response, data: MFAVerifyIn, background: BackgroundTasks | None = None,
) -> TokenOut:
    """Segundo paso del login: codigo de la app autenticadora (6 digitos) o un codigo de respaldo."""
    payload = decode_token(data.mfa_token, "mfa")
    user = db.get(User, int(payload["sub"]))
    invalido = HTTPException(status.HTTP_401_UNAUTHORIZED, "Codigo invalido o token vencido")
    if not user or not user.mfa_enabled:
        raise invalido

    if es_codigo_totp(data.code):
        if not verify_mfa_code(decrypt_mfa_secret(user.mfa_secret), data.code):
            raise invalido
        log_event(db, "LOGIN_MFA_SUCCESS", user.id)
    else:
        quedan = usar_codigo_respaldo(db, user, data.code)
        if quedan is None:
            raise invalido
        log_event(db, "LOGIN_MFA_BACKUP_CODE", user.id, f"quedan={quedan}")
        avisar_seguridad(
            db, background, user, "Se uso un codigo de respaldo",
            f"Se inicio sesion en tu cuenta con un codigo de respaldo del MFA. Te quedan {quedan} codigos sin usar."
            + (" Genera codigos nuevos desde Configuracion > Seguridad." if quedan <= 2 else ""),
        )

    return issue_tokens(db, user, response)


def leer_refresh_token(request: Request, data: RefreshIn | None) -> str:
    """El refresh token viene en el body (Postman/apps) o en la cookie httpOnly (navegador)."""
    token = (data.refresh_token if data else None) or request.cookies.get(REFRESH_COOKIE)
    if not token:
        raise INVALID
    return token


def renovar_sesion(db: Session, request: Request, response: Response, data: RefreshIn | None) -> TokenOut:
    payload = decode_token(leer_refresh_token(request, data), "refresh")

    stored = db.scalar(select(RefreshToken).where(RefreshToken.jti == payload["jti"]))
    if not stored or stored.revoked:
        raise INVALID

    user = db.get(User, stored.user_id)
    if not user or not user.is_active:
        raise INVALID

    stored.revoked = True
    db.commit()

    return issue_tokens(db, user, response, stored.session_id, stored.session_started_at)


def cerrar_sesion(db: Session, request: Request, response: Response, data: RefreshIn | None) -> None:
    # Siempre se borran las cookies, aunque el token ya este vencido
    clear_auth_cookies(response)
    token = (data.refresh_token if data else None) or request.cookies.get(REFRESH_COOKIE)
    if not token:
        return
    try:
        payload = decode_token(token, "refresh")
    except HTTPException:
        return
    stored = db.scalar(select(RefreshToken).where(RefreshToken.jti == payload["jti"]))
    if stored and not stored.revoked:
        stored.revoked = True
        db.commit()
        log_event(db, "LOGOUT", stored.user_id)


def mi_perfil(db: Session, user: User) -> UserOut:
    out = to_user_out(user)
    out.permissions = sorted(effective_permissions(db, user))
    return out


def actualizar_mi_perfil(db: Session, user: User, data: SelfUpdateIn) -> UserOut:
    if data.full_name is not None:
        user.full_name = data.full_name.strip()
    if data.phone_number is not None:
        try:
            user.phone_number = _telefono(data.phone_number)
        except ValueError as e:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e)) from e
    db.commit()
    db.refresh(user)
    log_event(db, "PROFILE_UPDATED", user.id)
    return to_user_out(user)


def solicitar_recuperacion(db: Session, data: ForgotPasswordIn) -> dict:
    user = db.scalar(select(User).where(User.email == data.email.lower()))

    if user and user.is_active:
        code = generate_otp_code()
        db.add(PasswordResetOtp(
            user_id=user.id,
            code_hash=hash_otp_code(code),
            expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=settings.OTP_MINUTES),
        ))
        db.commit()

        text_body = (
            f"Hola {user.full_name},\n\n"
            f"Tu codigo de recuperacion es: {code}\n\n"
            f"Este codigo vence en {settings.OTP_MINUTES} minutos.\n"
            "Si no solicitaste esto, ignora este mensaje."
        )
        html_body = f"""\
<html>
  <body style="font-family: Arial, sans-serif; background-color: #f4f4f7; padding: 24px;">
    <div style="max-width: 480px; margin: 0 auto; background: #ffffff; border-radius: 8px; padding: 32px; box-shadow: 0 2px 8px rgba(0,0,0,0.08);">
      <h2 style="color: #1a1a2e; margin-top: 0;">Recuperacion de contrasena</h2>
      <p style="color: #333; font-size: 15px;">Hola <strong>{user.full_name}</strong>,</p>
      <p style="color: #333; font-size: 15px;">
        Usa el siguiente codigo para restablecer tu contrasena en Odonty:
      </p>
      <div style="text-align: center; margin: 28px 0;">
        <span style="display: inline-block; font-size: 32px; letter-spacing: 8px; font-weight: bold; color: #4f46e5; background: #eef2ff; padding: 16px 24px; border-radius: 8px;">
          {code}
        </span>
      </div>
      <p style="color: #666; font-size: 13px;">
        Este codigo vence en {settings.OTP_MINUTES} minutos.
      </p>
      <p style="color: #999; font-size: 12px; margin-top: 24px;">
        Si no solicitaste este cambio, puedes ignorar este correo con tranquilidad.
      </p>
    </div>
  </body>
</html>
"""
        send_email(
            to=user.email,
            subject="Codigo de recuperacion - Odonty",
            body=text_body,
            html_body=html_body,
        )
        log_event(db, "PASSWORD_RESET_REQUESTED", user.id)

    return {"detail": "Si el correo existe, recibiras un codigo de recuperacion"}


def restablecer_contrasena(db: Session, data: ResetPasswordIn, background: BackgroundTasks | None = None) -> dict:
    user = db.scalar(select(User).where(User.email == data.email.lower()))
    if not user:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Codigo invalido o expirado")

    now = datetime.now(UTC).replace(tzinfo=None)
    otp = db.scalar(
        select(PasswordResetOtp)
        .where(PasswordResetOtp.user_id == user.id, PasswordResetOtp.used.is_(False))
        .order_by(PasswordResetOtp.id.desc())
    )

    if not otp or otp.expires_at < now:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Codigo invalido o expirado")

    if otp.attempts >= settings.MAX_OTP_ATTEMPTS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Demasiados intentos, solicita un codigo nuevo")

    if otp.code_hash != hash_otp_code(data.code):
        otp.attempts += 1
        db.commit()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Codigo invalido o expirado")

    if verify_password(data.new_password, user.hashed_password):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "La nueva contrasena debe ser distinta a la anterior")

    user.hashed_password = hash_password(data.new_password)
    user.must_change_password = False
    otp.used = True
    revoke_all_refresh_tokens(db, user.id)
    db.commit()
    log_event(db, "PASSWORD_RESET_DONE", user.id)
    avisar_seguridad(db, background, user, "Tu contrasena se restablecio",
                     "Se restablecio la contrasena de tu cuenta con el codigo enviado a tu correo "
                     "y se cerraron todas tus sesiones.")

    return {"detail": "Contrasena actualizada correctamente"}


def cambiar_contrasena(
    db: Session, user: User, data: ChangePasswordIn, background: BackgroundTasks | None = None,
) -> None:
    if not verify_password(data.current_password, user.hashed_password):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "La contrasena actual no es correcta")
    if verify_password(data.new_password, user.hashed_password):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "La nueva contrasena debe ser distinta a la actual")

    user.hashed_password = hash_password(data.new_password)
    user.must_change_password = False
    revoke_all_refresh_tokens(db, user.id)
    db.commit()
    log_event(db, "PASSWORD_CHANGED", user.id)
    avisar_seguridad(db, background, user, "Tu contrasena cambio",
                     "La contrasena de tu cuenta de Odonty se cambio y se cerraron todas tus sesiones.")


# ---------- MFA ----------

def configurar_mfa(db: Session, user: User) -> MFASetupOut:
    if user.mfa_enabled:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "El MFA ya esta activado")

    secret = generate_mfa_secret()
    user.mfa_secret = encrypt_mfa_secret(secret)
    db.commit()

    return MFASetupOut(secret=secret, otpauth_uri=get_totp_uri(secret, user.email))


def activar_mfa(db: Session, user: User, data: MFACodeIn, background: BackgroundTasks | None = None) -> dict:
    if user.mfa_enabled:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "El MFA ya esta activado")
    if not user.mfa_secret:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Primero debes llamar a /mfa/setup")
    if not es_codigo_totp(data.code) or not verify_mfa_code(decrypt_mfa_secret(user.mfa_secret), data.code):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Codigo incorrecto")

    user.mfa_enabled = True
    codigos = generar_codigos_respaldo(db, user)
    db.commit()
    log_event(db, "MFA_ENABLED", user.id)
    avisar_seguridad(db, background, user, "Activaste la autenticacion en dos pasos",
                     "Se activo la autenticacion en dos pasos (MFA) en tu cuenta.")
    return {
        "detail": "MFA activado correctamente",
        "backup_codes": codigos,
        "aviso": "Guarda estos codigos de respaldo en un lugar seguro. Cada uno sirve una sola vez "
                 "y no se volveran a mostrar.",
    }


def desactivar_mfa(db: Session, user: User, data: MFACodeIn, background: BackgroundTasks | None = None) -> dict:
    """Se confirma con el codigo de la app o con un codigo de respaldo (si perdio el celular)."""
    if not user.mfa_enabled:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Codigo incorrecto")
    if es_codigo_totp(data.code):
        valido = verify_mfa_code(decrypt_mfa_secret(user.mfa_secret), data.code)
    else:
        valido = usar_codigo_respaldo(db, user, data.code) is not None
    if not valido:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Codigo incorrecto")

    user.mfa_enabled = False
    user.mfa_secret = None
    db.execute(delete(MfaBackupCode).where(MfaBackupCode.user_id == user.id))
    db.commit()
    log_event(db, "MFA_DISABLED", user.id)
    avisar_seguridad(db, background, user, "Desactivaste la autenticacion en dos pasos",
                     "Se desactivo la autenticacion en dos pasos (MFA) de tu cuenta.")
    return {"detail": "MFA desactivado"}


# ---------- Codigos de respaldo del MFA ----------

_ALFABETO_RESPALDO = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # sin 0/O ni 1/I/L para no confundirlos
CANTIDAD_CODIGOS_RESPALDO = 8


def es_codigo_totp(code: str) -> bool:
    return len(code) == 6 and code.isdigit()


def _normalizar_respaldo(code: str) -> str:
    return code.replace("-", "").replace(" ", "").upper()


def _hash_respaldo(code: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), _normalizar_respaldo(code).encode(), hashlib.sha256).hexdigest()


def generar_codigos_respaldo(db: Session, user: User) -> list[str]:
    """Reemplaza los codigos anteriores por 8 nuevos (formato XXXXX-XXXXX). No hace commit."""
    db.execute(delete(MfaBackupCode).where(MfaBackupCode.user_id == user.id))
    codigos = []
    for _ in range(CANTIDAD_CODIGOS_RESPALDO):
        crudo = "".join(secrets.choice(_ALFABETO_RESPALDO) for _ in range(10))
        codigos.append(f"{crudo[:5]}-{crudo[5:]}")
        db.add(MfaBackupCode(user_id=user.id, code_hash=_hash_respaldo(crudo)))
    return codigos


def usar_codigo_respaldo(db: Session, user: User, code: str) -> int | None:
    """Marca el codigo como usado. Devuelve cuantos quedan, o None si no es valido."""
    buscado = _hash_respaldo(code)
    disponibles = db.scalars(
        select(MfaBackupCode)
        .where(MfaBackupCode.user_id == user.id, MfaBackupCode.used_at.is_(None))
        .with_for_update()
    ).all()
    encontrado = next((c for c in disponibles if hmac.compare_digest(c.code_hash, buscado)), None)
    if not encontrado:
        return None
    encontrado.used_at = utcnow()
    db.commit()
    return len(disponibles) - 1


def estado_codigos_respaldo(db: Session, user: User) -> dict:
    if not user.mfa_enabled:
        return {"mfa_enabled": False, "remaining": 0, "total": 0, "generated_at": None}
    codigos = db.scalars(select(MfaBackupCode).where(MfaBackupCode.user_id == user.id)).all()
    return {
        "mfa_enabled": True,
        "remaining": sum(1 for c in codigos if c.used_at is None),
        "total": len(codigos),
        "generated_at": min((c.created_at for c in codigos), default=None),
    }


def regenerar_codigos_respaldo(
    db: Session, user: User, data: MFACodeIn, background: BackgroundTasks | None = None,
) -> dict:
    """Pide el codigo de la app autenticadora para confirmar. Los codigos anteriores dejan de servir."""
    if not user.mfa_enabled:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Primero activa el MFA")
    if not es_codigo_totp(data.code) or not verify_mfa_code(decrypt_mfa_secret(user.mfa_secret), data.code):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Codigo incorrecto")
    codigos = generar_codigos_respaldo(db, user)
    db.commit()
    log_event(db, "MFA_BACKUP_CODES_REGENERATED", user.id)
    avisar_seguridad(db, background, user, "Generaste codigos de respaldo nuevos",
                     "Se generaron codigos de respaldo nuevos para tu MFA. Los anteriores ya no sirven.")
    return {
        "detail": "Codigos de respaldo generados",
        "backup_codes": codigos,
        "aviso": "Guarda estos codigos en un lugar seguro. Los anteriores ya no sirven.",
    }


# ---------- Sesiones abiertas ----------

def _describir_equipo(user_agent: str | None) -> str:
    """Nombre corto del navegador y sistema, ej. 'Chrome en Windows'."""
    ua = user_agent or ""
    if not ua:
        return "Equipo desconocido"
    navegador = next((n for clave, n in (
        ("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"),
        ("Safari/", "Safari"), ("PostmanRuntime", "Postman"), ("python-httpx", "Cliente Python"),
        ("testclient", "Cliente de pruebas"),
    ) if clave in ua), "Navegador")
    sistema = next((n for clave, n in (
        ("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"),
        ("Mac OS", "macOS"), ("Linux", "Linux"),
    ) if clave in ua), None)
    return f"{navegador} en {sistema}" if sistema else navegador


def listar_sesiones(db: Session, user: User) -> list[dict]:
    """Sesiones abiertas del usuario (una por equipo donde inicio sesion), la mas reciente primero."""
    tokens = db.scalars(
        select(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked.is_(False), RefreshToken.expires_at > utcnow())
        .order_by(RefreshToken.created_at.desc())
    ).all()
    actual = db.info.get("session_id")
    vistas: dict[str, dict] = {}
    for t in tokens:
        sid = t.session_id or f"t{t.id}"
        if sid in vistas:
            continue
        vistas[sid] = {
            "id": sid,
            "device": _describir_equipo(t.user_agent),
            "user_agent": t.user_agent,
            "ip_address": t.ip_address,
            "started_at": t.session_started_at or t.created_at,
            "last_activity_at": t.created_at,
            "expires_at": t.expires_at,
            "current": actual is not None and sid == actual,
        }
    return list(vistas.values())


def cerrar_sesion_por_id(db: Session, user: User, session_id: str) -> None:
    query = update(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.revoked.is_(False))
    if session_id.startswith("t") and session_id[1:].isdigit():
        query = query.where(RefreshToken.id == int(session_id[1:]), RefreshToken.session_id.is_(None))
    else:
        query = query.where(RefreshToken.session_id == session_id)
    if not db.execute(query.values(revoked=True)).rowcount:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Sesion no encontrada o ya cerrada")
    db.commit()
    log_event(db, "SESSION_REVOKED", user.id, f"sesion={session_id[:8]}")


def cerrar_otras_sesiones(db: Session, user: User) -> dict:
    """Cierra todas las sesiones menos la actual."""
    cerradas = revoke_all_refresh_tokens(db, user.id, except_session=db.info.get("session_id"))
    db.commit()
    log_event(db, "SESSIONS_REVOKED_OTHERS", user.id, f"cerradas={cerradas}")
    return {"detail": "Se cerraron las demas sesiones", "closed": cerradas}


# ---------- Avisos de seguridad por correo ----------

def avisar_seguridad(db: Session, background: BackgroundTasks | None, user: User, titulo: str, mensaje: str) -> None:
    """Correo al usuario cuando cambia algo de seguridad en su cuenta (se envia despues de responder)."""
    if background is None or not user.email:
        return
    cuando = datetime.now(ZoneInfo("America/Bogota")).strftime("%d/%m/%Y %I:%M %p")
    background.add_task(
        send_security_alert_email, user.email, user.full_name, titulo, mensaje, cuando,
        db.info.get("ip"), _describir_equipo(db.info.get("user_agent")),
    )


# ======================================================================
# Usuarios del personal
# ======================================================================

def get_target_user(db: Session, user_id: int) -> User:
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Usuario no encontrado")
    return target


def crear_usuario(db: Session, background: BackgroundTasks, actor: User, data: UserCreateIn) -> UserOut:
    # Un admin normal solo puede crear estos 3 roles (igual que en change_role)
    if actor.role.name != "super_admin" and data.role not in ADMIN_ALLOWED_ROLES:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Un admin solo puede crear odontologo o recepcionista",
        )

    email = data.email.lower()  # el login busca en minusculas

    exists = db.scalar(
        select(User).where(
            or_(User.email == email, User.document_number == data.document_number)
        )
    )
    if exists:
        raise HTTPException(status.HTTP_409_CONFLICT, "Ya existe un usuario con ese correo o documento")

    role = db.scalar(select(Role).where(Role.name == data.role))
    if not role:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Rol invalido")

    temp_password = generate_temp_password()

    user = User(
        email=email,
        document_number=data.document_number,
        full_name=data.full_name,
        phone_number=data.phone_number,
        professional_registry=data.professional_registry,
        role_id=role.id,
        hashed_password=hash_password(temp_password),
        is_active=True,
        must_change_password=True,
        clinic_id=actor.clinic_id,
    )

    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Ya existe un usuario con ese correo o documento") from exc
    db.refresh(user)

    background.add_task(send_welcome_email, user.email, user.full_name, temp_password)
    log_event(db, "USER_CREATED", actor.id, f"target={user.id} rol={data.role}")
    return to_user_out(user)


def cambiar_rol(db: Session, actor: User, user_id: int, data: RoleChangeIn) -> UserOut:
    target = get_target_user(db, user_id)

    if actor.id == target.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "No puedes modificar tu propio rol")

    if target.role.name == "super_admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "El super admin no se puede modificar")

    if actor.role.name != "super_admin":
        if target.clinic_id != actor.clinic_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Usuario no encontrado")
        # Un admin normal solo puede tocar y asignar estos 3 roles
        if target.role.name not in ADMIN_ALLOWED_ROLES:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Un admin no puede modificar a otro admin")
        if data.role not in ADMIN_ALLOWED_ROLES:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Un admin solo puede asignar odontologo o recepcionista")

    if data.role == "super_admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "No se puede asignar el rol super admin")

    new_role = db.scalar(select(Role).where(Role.name == data.role))
    if not new_role:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Rol invalido")

    if target.role_id != new_role.id:
        # Los permisos personalizados eran para el rol anterior: se descartan
        db.execute(delete(UserPermissionOverride).where(UserPermissionOverride.user_id == target.id))
    target.role_id = new_role.id
    db.commit()
    db.refresh(target)
    log_event(db, "ROLE_CHANGED", actor.id, f"target={target.id} nuevo_rol={data.role}")
    return to_user_out(target)


def cambiar_activo(db: Session, actor: User, user_id: int, data: ActiveChangeIn) -> UserOut:
    target = get_target_user(db, user_id)

    if actor.id == target.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "No puedes activar o desactivar tu propia cuenta")

    if target.role.name == "super_admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "El super admin no se puede modificar")

    if actor.role.name != "super_admin" and target.clinic_id != actor.clinic_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Usuario no encontrado")

    target.is_active = data.is_active
    db.commit()
    db.refresh(target)

    if not data.is_active:
        # Si lo desactivan, se le cierran todas las sesiones activas de inmediato.
        revoke_all_refresh_tokens(db, target.id)
        db.commit()

    log_event(db, "USER_ACTIVE_CHANGED", actor.id, f"target={target.id} is_active={data.is_active}")
    return to_user_out(target)


def bitacora(db: Session, actor: User, limit: int):
    from app.audit.service import listar_eventos

    eventos, _ = listar_eventos(db, actor, limit, 0)
    return eventos


def listar_usuarios(db: Session, actor: User, search: str | None, role: str | None, is_active: bool | None,
                    limit: int, offset: int) -> tuple[list[UserOut], int]:
    query = select(User)
    if actor.role.name != "super_admin":
        query = query.where(User.clinic_id == actor.clinic_id)
    if search:
        like = f"%{search.strip()}%"
        query = query.where(or_(User.full_name.ilike(like), User.email.ilike(like)))
    if role:
        query = query.join(Role, User.role_id == Role.id).where(Role.name == role)
    if is_active is not None:
        query = query.where(User.is_active == is_active)

    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    items = db.scalars(query.order_by(User.id).limit(limit).offset(offset)).all()

    return [to_user_out(u) for u in items], total


def actualizar_usuario(db: Session, actor: User, user_id: int, data: UserUpdateIn) -> UserOut:
    target = get_target_user(db, user_id)

    if actor.id == target.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Para editar tu propio perfil usa /auth/me")

    if target.role.name == "super_admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "El super admin no se puede modificar")

    if actor.role.name != "super_admin":
        if target.clinic_id != actor.clinic_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Usuario no encontrado")
        if target.role.name not in ADMIN_ALLOWED_ROLES:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Un admin no puede modificar a otro admin")

    if data.email is not None:
        new_email = data.email.strip().lower()
        duplicado = db.scalar(select(User).where(User.email == new_email, User.id != target.id))
        if duplicado:
            raise HTTPException(status.HTTP_409_CONFLICT, "Ese correo ya esta en uso")
        target.email = new_email

    if data.phone_number is not None:
        try:
            target.phone_number = _telefono(data.phone_number)
        except ValueError as e:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e)) from e

    if data.full_name is not None:
        target.full_name = data.full_name.strip()

    if data.professional_registry is not None:
        target.professional_registry = data.professional_registry.strip().upper()

    db.commit()
    db.refresh(target)
    log_event(db, "USER_UPDATED", actor.id, f"target={target.id}")
    return to_user_out(target)


# ======================================================================
# Permisos por usuario
# ======================================================================

def permisos_editables(db: Session, actor: User) -> set[str]:
    """Un admin solo puede delegar permisos delegables que el mismo tenga."""
    if actor.role.name == "super_admin":
        return set(DELEGABLE)
    return DELEGABLE & effective_permissions(db, actor)


def usuario_de_mi_clinica(db: Session, user_id: int, actor: User) -> User:
    target = db.get(User, user_id)
    if not target or (actor.role.name != "super_admin" and target.clinic_id != actor.clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Usuario no encontrado")
    return target


def permisos_out(db: Session, target: User, actor: User) -> UserPermissionsOut:
    otorgados, quitados = overrides(db, target.id)
    return UserPermissionsOut(
        user_id=target.id,
        full_name=target.full_name,
        role_name=target.role.name,
        role_permissions=sorted(role_permissions(target)),
        granted=sorted(otorgados),
        revoked=sorted(quitados),
        effective=sorted(effective_permissions(db, target)),
        editable=sorted(permisos_editables(db, actor)) if target.role.name in ROLES_PERSONALIZABLES else [],
    )


def catalogo_permisos(db: Session) -> list[PermissionCatalogOut]:
    permisos = db.scalars(select(Permission).order_by(Permission.code)).all()
    return [PermissionCatalogOut(code=p.code, description=p.description, delegable=p.code in DELEGABLE) for p in permisos]


def permisos_de_usuario(db: Session, actor: User, user_id: int) -> UserPermissionsOut:
    return permisos_out(db, usuario_de_mi_clinica(db, user_id, actor), actor)


def asignar_permisos(db: Session, actor: User, user_id: int, data: UserPermissionsUpdateIn) -> UserPermissionsOut:
    target = usuario_de_mi_clinica(db, user_id, actor)
    if target.id == actor.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "No puedes cambiar tus propios permisos")
    if target.role.name not in ROLES_PERSONALIZABLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Solo se personalizan permisos de odontologos y recepcionistas")

    granted, revoked = set(data.granted), set(data.revoked)
    if granted & revoked:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Un permiso no puede estar otorgado y quitado a la vez")

    editables = permisos_editables(db, actor)
    no_permitidos = (granted | revoked) - editables
    if no_permitidos:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"No puedes dar ni quitar estos permisos: {', '.join(sorted(no_permitidos))}",
        )

    del_rol = role_permissions(target)
    granted -= del_rol  # si ya lo trae su rol no hace falta otorgarlo
    sobran = revoked - del_rol
    if sobran:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"No se puede quitar lo que su rol no trae: {', '.join(sorted(sobran))}",
        )

    ids = {p.code: p.id for p in db.scalars(select(Permission).where(Permission.code.in_(granted | revoked))).all()}
    db.execute(delete(UserPermissionOverride).where(UserPermissionOverride.user_id == target.id))
    for code in granted:
        db.add(UserPermissionOverride(user_id=target.id, permission_id=ids[code], allowed=True, created_by=actor.id))
    for code in revoked:
        db.add(UserPermissionOverride(user_id=target.id, permission_id=ids[code], allowed=False, created_by=actor.id))
    db.commit()

    log_event(db, "USER_PERMISSIONS_CHANGED", actor.id,
              f"target={target.id} +{','.join(sorted(granted)) or '-'} -{','.join(sorted(revoked)) or '-'}"[:300])
    return permisos_out(db, target, actor)
