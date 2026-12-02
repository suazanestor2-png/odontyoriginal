#!/usr/bin/env bash
# Copia de seguridad cifrada de la base de datos de Odonty.
#
# Uso:  DB_URL=... BACKUP_PASSPHRASE=... scripts/backup_db.sh [carpeta_destino]
#   DB_URL             cadena de conexion de Postgres (acepta el formato postgresql+psycopg:// del .env)
#   BACKUP_PASSPHRASE  clave para cifrar la copia (sin ella no se puede abrir)
#
# Genera odonty_AAAAMMDD_HHMM.dump.gpg: formato custom de pg_dump (se restaura con pg_restore),
# solo el esquema public (las tablas de la app y alembic_version), cifrado con AES-256.
set -euo pipefail

: "${DB_URL:?Falta DB_URL}"
: "${BACKUP_PASSPHRASE:?Falta BACKUP_PASSPHRASE}"
DESTINO="${1:-backups}"
mkdir -p "$DESTINO"

URL="${DB_URL/postgresql+psycopg:/postgresql:}"
FECHA="$(TZ=America/Bogota date +%Y%m%d_%H%M)"
ARCHIVO="$DESTINO/odonty_${FECHA}.dump"

pg_dump "$URL" --format=custom --compress=9 --schema=public --no-owner --no-privileges --file="$ARCHIVO"

# Comprobar que la copia se puede leer y que trae las tablas principales antes de cifrarla
CONTENIDO="$(pg_restore --list "$ARCHIVO")"
TABLAS="$(grep -c ' TABLE public ' <<<"$CONTENIDO" || true)"
for t in users patients appointments clinical_entries audit_logs alembic_version; do
  grep -q " TABLE public $t " <<<"$CONTENIDO" || { echo "La copia no trae la tabla $t" >&2; rm -f "$ARCHIVO"; exit 1; }
done

gpg --batch --yes --quiet --pinentry-mode loopback --passphrase "$BACKUP_PASSPHRASE" \
    --symmetric --cipher-algo AES256 --output "$ARCHIVO.gpg" "$ARCHIVO"
rm -f "$ARCHIVO"

echo "Copia lista: $ARCHIVO.gpg ($(du -h "$ARCHIVO.gpg" | cut -f1), $TABLAS tablas)"
