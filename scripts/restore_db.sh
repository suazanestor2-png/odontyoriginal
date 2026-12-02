#!/usr/bin/env bash
# Restaura una copia hecha con backup_db.sh.
#
# Uso:  DB_URL=... BACKUP_PASSPHRASE=... scripts/restore_db.sh odonty_AAAAMMDD_HHMM.dump.gpg
#
# OJO: borra y vuelve a crear las tablas de la app en la base de destino. Probar primero en una
# base de datos vacia (local o un proyecto de Supabase nuevo), nunca directo sobre produccion.
set -euo pipefail

: "${DB_URL:?Falta DB_URL}"
: "${BACKUP_PASSPHRASE:?Falta BACKUP_PASSPHRASE}"
CIFRADO="${1:?Indica el archivo .dump.gpg}"
URL="${DB_URL/postgresql+psycopg:/postgresql:}"
DUMP="$(mktemp --suffix=.dump)"
trap 'rm -f "$DUMP"' EXIT

gpg --batch --yes --quiet --pinentry-mode loopback --passphrase "$BACKUP_PASSPHRASE" \
    --decrypt --output "$DUMP" "$CIFRADO"
pg_restore --dbname="$URL" --clean --if-exists --no-owner --no-privileges --single-transaction "$DUMP"
echo "Restaurada $CIFRADO"
