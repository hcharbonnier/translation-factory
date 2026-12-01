#!/usr/bin/env bash
# Sauvegarde PostgreSQL de la base du pipeline (format custom pg_dump).
#
# Usage :
#   bash scripts/backup_db.sh                          # FACTORY_DB_URL, artifacts/backups
#   bash scripts/backup_db.sh --dest /srv/backups       # destination explicite
#   bash scripts/backup_db.sh --database-url URL        # base explicite (prime sur FACTORY_DB_URL)
#
# La base source est lue dans FACTORY_DB_URL, sauf --database-url. Le fichier
# produit est nomme factory-<UTC>.dump dans la destination (defaut
# artifacts/backups, surchargeable par --dest) et son chemin absolu est affiche
# sur la derniere ligne. Le script refuse d'ecraser une sauvegarde existante et
# n'affiche jamais le mot de passe de l'URL.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
DEFAULT_DEST="${REPO_ROOT}/artifacts/backups"

DATABASE_URL="${FACTORY_DB_URL:-}"
DEST="${DEFAULT_DEST}"

usage() {
  cat <<'EOF'
Sauvegarde PostgreSQL de la base du pipeline.

Usage:
  bash scripts/backup_db.sh [options]

Options:
  --database-url URL   base source (prioritaire sur FACTORY_DB_URL)
  --dest DIR           repertoire de destination (defaut: artifacts/backups)
  -h, --help           affiche cette aide

Sortie:
  Derniere ligne: chemin absolu du fichier .dump produit.
  Code retour non nul si pg_dump est absent, si la base est absente ou si le
  dump echoue. Aucun fichier existant n'est ecrase.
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
    --database-url)
      [ $# -ge 2 ] || die "--database-url requiert une valeur (voir --help)"
      DATABASE_URL="$2"
      shift 2
      ;;
    --database-url=*)
      DATABASE_URL="${1#*=}"
      shift
      ;;
    --dest)
      [ $# -ge 2 ] || die "--dest requiert une valeur (voir --help)"
      DEST="$2"
      shift 2
      ;;
    --dest=*)
      DEST="${1#*=}"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    --)
      shift
      break
      ;;
    *)
      die "argument inconnu: $1 (voir --help)"
      ;;
  esac
done

[ $# -eq 0 ] || die "argument positionnel inattendu: $1 (voir --help)"
[ -n "${DATABASE_URL}" ] || die "aucune base source: definissez FACTORY_DB_URL ou utilisez --database-url"
[ -n "${DEST}" ] || die "--dest ne peut pas etre vide"

command -v pg_dump >/dev/null 2>&1 || die "pg_dump introuvable dans PATH (installer postgresql-client)"

mkdir -p -- "${DEST}" || die "impossible de creer le repertoire de destination: ${DEST}"
DEST_ABS="$(cd -- "${DEST}" && pwd -P)" || die "destination invalide: ${DEST}"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${DEST_ABS}/factory-${STAMP}.dump"

[ ! -e "${OUT}" ] || die "refus d'ecraser un fichier existant: ${OUT}"

TMP="${OUT}.partial.$$"
cleanup() {
  rm -f -- "${TMP}" 2>/dev/null || true
}
trap cleanup EXIT

umask 077
export PGCONNECT_TIMEOUT="${PGCONNECT_TIMEOUT:-10}"

printf 'Sauvegarde de %s vers %s\n' "$(sanitize_url "${DATABASE_URL}")" "${OUT}" >&2

if ! pg_dump --dbname="${DATABASE_URL}" --format=custom --no-password --file="${TMP}"; then
  die "pg_dump a echoue: aucune sauvegarde ecrite"
fi
[ -s "${TMP}" ] || die "pg_dump n'a produit aucun fichier exploitable"

[ ! -e "${OUT}" ] || die "refus d'ecraser un fichier existant: ${OUT}"
mv -n -- "${TMP}" "${OUT}" 2>/dev/null || true
[ ! -e "${TMP}" ] || die "refus d'ecraser un fichier existant: ${OUT}"
[ -s "${OUT}" ] || die "fichier de sauvegarde absent ou vide: ${OUT}"

printf '%s\n' "${OUT}"
