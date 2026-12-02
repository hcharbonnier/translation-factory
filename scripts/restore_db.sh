#!/usr/bin/env bash
# Restauration d'une sauvegarde PostgreSQL dans une base cible explicite.
#
# Usage :
#   bash scripts/restore_db.sh DUMP --target-url URL
#   bash scripts/restore_db.sh DUMP --target-url URL --force
#
# La base cible est obligatoire (aucune valeur par defaut) ; elle doit deja
# exister. Si elle contient des donnees dans les tables coeur (works, arcs,
# chapters, segments, entities), le script refuse de restaurer sauf avec
# --force. Le mot de passe de l'URL n'est jamais affiche.

set -euo pipefail

DUMP=""
TARGET_URL=""
FORCE=0

usage() {
  cat <<'EOF'
Restauration PostgreSQL de la base du pipeline.

Usage:
  bash scripts/restore_db.sh DUMP --target-url URL [--force]

Arguments:
  DUMP                 fichier produit par scripts/backup_db.sh (format custom)

Options:
  --target-url URL     base cible explicite (obligatoire, aucune valeur par
                       defaut) ; la base doit deja exister
  --force              restaure meme si les tables coeur sont non vides
                       (ajoute --clean --if-exists au pg_restore)
  -h, --help           affiche cette aide

La restauration est atomique (--single-transaction) et ignore les
proprietaires et privileges du dump (--no-owner --no-privileges), adapte a un
exercice de reprise sur une base jetable. L'archive est validee
(pg_restore --list) avant tout acces en ecriture a la cible.
EOF
}

die() {
  printf 'ERREUR: %s\n' "$*" >&2
  exit 1
}

sanitize_url() {
  printf '%s' "$1" | sed -E 's#(://[^:/@]*:)[^@/]*@#\1***@#'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --target-url)
      [ $# -ge 2 ] || die "--target-url requiert une valeur (voir --help)"
      TARGET_URL="$2"
      shift 2
      ;;
    --target-url=*)
      TARGET_URL="${1#*=}"
      shift
      ;;
    --force)
      FORCE=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    --)
      shift
      while [ $# -gt 0 ]; do
        [ -z "${DUMP}" ] || die "un seul fichier de sauvegarde attendu (voir --help)"
        DUMP="$1"
        shift
      done
      ;;
    -*)
      die "argument inconnu: $1 (voir --help)"
      ;;
    *)
      [ -z "${DUMP}" ] || die "un seul fichier de sauvegarde attendu (voir --help)"
      DUMP="$1"
      shift
      ;;
  esac
done

[ -n "${DUMP}" ] || die "aucune sauvegarde indiquee (voir --help)"
[ -n "${TARGET_URL}" ] || die "aucune base cible: --target-url est obligatoire (aucune valeur par defaut)"
[ -f "${DUMP}" ] || die "fichier de sauvegarde introuvable: ${DUMP}"
[ -r "${DUMP}" ] || die "fichier de sauvegarde illisible: ${DUMP}"
[ -s "${DUMP}" ] || die "fichier de sauvegarde vide: ${DUMP}"

command -v pg_restore >/dev/null 2>&1 || die "pg_restore introuvable dans PATH (installer postgresql-client)"
command -v psql >/dev/null 2>&1 || die "psql introuvable dans PATH (installer postgresql-client)"

pg_restore --list "${DUMP}" >/dev/null 2>&1 \
  || die "archive invalide ou illisible (pg_restore --list a echoue): ${DUMP}"

export PGCONNECT_TIMEOUT="${PGCONNECT_TIMEOUT:-10}"

CORE_TABLES="works arcs chapters segments entities"
CORE_TOTAL=0
EXISTING=0
NONEMPTY=""
MISSING=""

for table in ${CORE_TABLES}; do
  CORE_TOTAL=$((CORE_TOTAL + 1))
  exists="$(psql --no-password "${TARGET_URL}" -v ON_ERROR_STOP=1 -tAc \
    "SELECT to_regclass('public.${table}') IS NOT NULL" 2>/dev/null)" \
    || die "impossible d'interroger la base cible: $(sanitize_url "${TARGET_URL}")"
  case "${exists}" in
    t|true|1) EXISTING=$((EXISTING + 1)) ;;
    *) MISSING="${MISSING} ${table}"; continue ;;
  esac
  has_rows="$(psql --no-password "${TARGET_URL}" -v ON_ERROR_STOP=1 -tAc \
    "SELECT EXISTS (SELECT 1 FROM public.${table} LIMIT 1)" 2>/dev/null)" \
    || die "impossible de lire la table ${table} dans la base cible"
  case "${has_rows}" in
    t|true|1) NONEMPTY="${NONEMPTY} ${table}" ;;
  esac
done

PARTIAL=0
if [ "${EXISTING}" -gt 0 ] && [ "${EXISTING}" -lt "${CORE_TOTAL}" ]; then
  PARTIAL=1
fi

if [ -n "${NONEMPTY}" ] || [ "${PARTIAL}" = 1 ]; then
  REASON=""
  if [ -n "${NONEMPTY}" ]; then
    REASON="donnees dans:${NONEMPTY}"
  fi
  if [ "${PARTIAL}" = 1 ]; then
    if [ -n "${REASON}" ]; then
      REASON="${REASON}; "
    fi
    REASON="${REASON}schema coeur incomplet (tables absentes:${MISSING})"
  fi
  if [ "${FORCE}" != 1 ]; then
    die "la base cible n'est pas vide (${REASON}); utiliser --force pour ecraser"
  fi
  printf 'AVERTISSEMENT: --force, restauration par-dessus: %s\n' "${REASON}" >&2
fi

printf 'Restauration de %s vers %s\n' "${DUMP}" "$(sanitize_url "${TARGET_URL}")" >&2

RESTORE_ARGS=(--dbname="${TARGET_URL}" --no-owner --no-privileges --no-password --single-transaction)
if [ "${FORCE}" = 1 ]; then
  RESTORE_ARGS+=(--clean --if-exists)
fi

if ! pg_restore "${RESTORE_ARGS[@]}" "${DUMP}"; then
  die "pg_restore a echoue: la base cible est inchangee (transaction annulee)"
fi

printf 'Restauration terminee dans %s\n' "$(sanitize_url "${TARGET_URL}")"
