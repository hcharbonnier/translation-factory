#!/usr/bin/env bash
# Déploiement de la stack translation-factory : build des images + docker compose up.
#
# Usage (depuis WSL) :
#   bash scripts/deploy.sh                # build, migrations, démarrage, attente web
#   bash scripts/deploy.sh --no-build     # déploiement rapide (images déjà buildées)
#   bash scripts/deploy.sh --recreate     # force la recréation des conteneurs
#   bash scripts/deploy.sh --logs         # puis suit les logs web + worker
#   bash scripts/deploy.sh --status       # n'affiche que l'état de la stack
#
# Prérequis : Docker avec intégration WSL (`docker` joignable depuis WSL),
# fichier `.env` à la racine (voir `.env.example` : FACTORY_LLM_*).
# Note : build depuis /mnt/c… fonctionnel mais lent (système de fichiers 9p) ;
# un clone sous le filesystem WSL (~/…) accélère nettement les itérations.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

BUILD=1
RECREATE=0
FOLLOW_LOGS=0
STATUS_ONLY=0

usage() {
  sed -n '2,15p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --no-build) BUILD=0 ;;
    --recreate) RECREATE=1 ;;
    --logs) FOLLOW_LOGS=1 ;;
    --status) STATUS_ONLY=1 ;;
    -h|--help) usage 0 ;;
    *) echo "option inconnue : $1" >&2; usage 1 ;;
  esac
  shift
done

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31mERREUR\033[0m %s\n' "$*" >&2; exit 1; }

# --- Prérequis ---------------------------------------------------------------

command -v docker >/dev/null 2>&1 || die "docker introuvable (intégration WSL activée ?)"
if docker compose version >/dev/null 2>&1; then
  dc() { docker compose "$@"; }
elif command -v docker-compose >/dev/null 2>&1; then
  dc() { docker-compose "$@"; }
else
  die "ni 'docker compose' ni 'docker-compose' disponible"
fi

[ -f .env ] || warn "fichier .env absent : FACTORY_LLM_BASE_URL / FACTORY_LLM_API_KEY manqueront (voir .env.example)"

if [ "${STATUS_ONLY}" = 1 ]; then
  dc ps
  exit 0
fi

trap 'warn "déploiement interrompu — voir : docker compose logs web worker"' ERR

# --- Build -------------------------------------------------------------------

if [ "${BUILD}" = 1 ]; then
  log "Build des images (webui + python)…"
  dc build
else
  log "Build ignoré (--no-build)"
fi

# --- Base de données + migrations --------------------------------------------

log "Démarrage de PostgreSQL…"
dc up -d postgres

log "Attente de PostgreSQL…"
for _ in $(seq 1 30); do
  if dc exec -T postgres pg_isready -U factory -d factory >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
dc exec -T postgres pg_isready -U factory -d factory >/dev/null 2>&1 || die "PostgreSQL non prêt"

log "Migrations Alembic (idempotent)…"
dc run --rm cli translate-factory migrate

# --- Reste de la stack --------------------------------------------------------

UP_ARGS=(up -d)
[ "${RECREATE}" = 1 ] && UP_ARGS+=(--force-recreate)
log "Démarrage de la stack (${UP_ARGS[*]})…"
dc "${UP_ARGS[@]}"

# --- Attente de la webui ------------------------------------------------------

log "Attente de l'API web (http://localhost:8000)…"
for _ in $(seq 1 30); do
  code="$(curl -s -o /dev/null -w '%{http_code}' http://localhost:8000/api/system/health || true)"
  if [ "${code}" != "000" ] && [ -n "${code}" ]; then
    log "API web en ligne (HTTP ${code} — 401 = normal sans session)"
    break
  fi
  sleep 2
done

# --- État ---------------------------------------------------------------------

log "État de la stack :"
dc ps

cat <<'EOF'

URLs :
  webui          http://localhost:8000    (seed admin/admin → changement de mot de passe forcé)
  temporal UI    http://localhost:8233

Debug :
  docker compose logs -f web worker       # logs applicatifs
  docker compose run --rm cli translate-factory status
  docker compose run --rm cli translate-factory migrate   # re-appliquer les migrations

EOF

if [ "${FOLLOW_LOGS}" = 1 ]; then
  log "Suivi des logs web + worker (Ctrl-C pour quitter)…"
  dc logs -f --tail=100 web worker
fi
