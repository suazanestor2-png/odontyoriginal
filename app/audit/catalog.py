"""Nombre en espanol y categoria de cada accion de la bitacora (para mostrarla y filtrarla)."""

# codigo -> (descripcion, categoria)
ACCIONES: dict[str, tuple[str, str]] = {
    # Sesion y seguridad de la cuenta
    "LOGIN_SUCCESS": ("Inicio sesion", "Sesion"),
    "LOGIN_MFA_REQUIRED": ("Ingreso la clave; se le pidio el codigo MFA", "Sesion"),
    "LOGIN_MFA_SUCCESS": ("Inicio sesion con codigo MFA", "Sesion"),
    "LOGIN_MFA_BACKUP_CODE": ("Inicio sesion con un codigo de respaldo", "Sesion"),
    "LOGIN_FAILED": ("Intento de inicio de sesion fallido", "Sesion"),
    "LOGIN_BLOCKED": ("Intento de ingreso con la cuenta bloqueada", "Sesion"),
    "LOGIN_CLINIC_NOT_ACTIVE": ("Intento de ingreso con la clinica sin aprobar", "Sesion"),
    "ACCOUNT_LOCKED": ("Cuenta bloqueada por intentos fallidos", "Sesion"),
    "LOGOUT": ("Cerro sesion", "Sesion"),
    "SESSION_REVOKED": ("Cerro una sesion desde otro equipo", "Sesion"),
    "SESSIONS_REVOKED_OTHERS": ("Cerro todas sus otras sesiones", "Sesion"),
    "PASSWORD_CHANGED": ("Cambio su contrasena", "Seguridad"),
    "PASSWORD_RESET_REQUESTED": ("Pidio recuperar la contrasena", "Seguridad"),
    "PASSWORD_RESET_DONE": ("Restablecio la contrasena con el codigo del correo", "Seguridad"),
    "MFA_ENABLED": ("Activo la autenticacion en dos pasos", "Seguridad"),
    "MFA_DISABLED": ("Desactivo la autenticacion en dos pasos", "Seguridad"),
    "MFA_BACKUP_CODES_REGENERATED": ("Genero codigos de respaldo nuevos", "Seguridad"),
    "PROFILE_UPDATED": ("Actualizo sus datos personales", "Seguridad"),
    # Usuarios y permisos
    "USER_CREATED": ("Creo un usuario", "Usuarios"),
    "USER_UPDATED": ("Modifico los datos de un usuario", "Usuarios"),
    "ROLE_CHANGED": ("Cambio el rol de un usuario", "Usuarios"),
    "USER_ACTIVE_CHANGED": ("Activo o desactivo un usuario", "Usuarios"),
    "USER_PERMISSIONS_CHANGED": ("Cambio los permisos de un usuario", "Usuarios"),
    # Clinicas y suscripciones
    "CLINIC_REGISTERED": ("Registro una clinica nueva", "Clinica"),
    "CLINIC_REVIEWED": ("Aprobo o rechazo una clinica", "Clinica"),
    "CLINIC_PROFILE_UPDATED": ("Modifico la configuracion de la clinica", "Clinica"),
    "CLINIC_LOGO_UPDATED": ("Cambio el logo de la clinica", "Clinica"),
    "SUBSCRIPTION_PLAN_UPDATED": ("Modifico un plan de suscripcion", "Clinica"),
    "SUBSCRIPTION_RENEWED": ("Registro la renovacion de una suscripcion", "Clinica"),
    # Pacientes y datos personales
    "PATIENT_REGISTERED": ("Registro un paciente", "Pacientes"),
    "PATIENT_PROFILE_UPDATED": ("Modifico los datos de un paciente", "Pacientes"),
    "PRIVACY_POLICY_PUBLISHED": ("Publico una version de la politica de datos", "Pacientes"),
    "CONSENT_REGISTERED": ("Registro la autorizacion de datos de un paciente", "Pacientes"),
    "CONSENT_REVOKED": ("Registro que un paciente retiro su autorizacion", "Pacientes"),
    # Agenda
    "APPOINTMENT_CREATED": ("Agendo una cita", "Citas"),
    "APPOINTMENT_RESCHEDULED": ("Reprogramo una cita", "Citas"),
    "APPOINTMENT_CANCELLED": ("Cancelo una cita", "Citas"),
    "APPOINTMENT_STATUS_CHANGED": ("Cambio el estado de una cita", "Citas"),
    "CONTROL_CREATED": ("Programo un control", "Citas"),
    "CONTROL_UPDATED": ("Actualizo un control", "Citas"),
    "WHATSAPP_OPENED": ("Abrio un chat de WhatsApp con un paciente", "Pacientes"),
    # Informacion clinica
    "CLINICAL_ENTRY_CREATED": ("Registro una consulta en la historia clinica", "Historia clinica"),
    "CLINICAL_NOTE_ADDED": ("Agrego una nota aclaratoria", "Historia clinica"),
    "ODONTOGRAM_ENTRY_CREATED": ("Registro un hallazgo en el odontograma", "Historia clinica"),
    # Facturacion
    "INVOICE_CREATED": ("Creo una factura", "Facturacion"),
    "PAYMENT_REGISTERED": ("Registro un pago", "Facturacion"),
    "INVOICE_VOIDED": ("Anulo una factura", "Facturacion"),
    "INVOICE_PDF_DOWNLOADED": ("Descargo el PDF de una factura", "Facturacion"),
    "EXPENSE_CREATED": ("Registro un gasto", "Facturacion"),
    "EXPENSE_PAID": ("Marco un gasto como pagado", "Facturacion"),
    "EXPENSE_VOIDED": ("Anulo un gasto", "Facturacion"),
    "BILLING_SETTINGS_UPDATED": ("Modifico la configuracion de facturacion", "Facturacion"),
    # La propia auditoria
    "AUDIT_EXPORTED": ("Descargo la bitacora de auditoria", "Seguridad"),
}

CATEGORIAS = sorted({c for _, c in ACCIONES.values()})

# Clave del detalle -> tipo de registro afectado. Ej. "appointment=15" -> ("appointment", 15)
ENTIDADES = {
    "target": "user",
    "patient": "patient",
    "appointment": "appointment",
    "invoice": "invoice",
    "expense": "expense",
    "control": "control",
    "clinic": "clinic",
    "consent": "consent",
    "historia": "clinical_entry",
    "odontograma": "odontogram_entry",
}
# Acciones cuyo "entry=N" apunta a una tabla distinta
ENTRY_POR_ACCION = {
    "CLINICAL_ENTRY_CREATED": "clinical_entry",
    "ODONTOGRAM_ENTRY_CREATED": "odontogram_entry",
}


def describir(action: str) -> tuple[str, str]:
    return ACCIONES.get(action, (action.replace("_", " ").capitalize(), "Otros"))
