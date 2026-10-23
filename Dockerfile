FROM node:22-alpine AS webui
WORKDIR /src/webui
COPY webui/package*.json ./
RUN npm ci
COPY webui/ ./
# Bundles d'interface (un fichier JSON par langue) : importés par le front,
# lus et enrichis par le backend (traduction d'une nouvelle langue).
COPY locales/ /src/locales/
RUN npm run build

FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN pip install uv && uv sync --frozen --no-dev

COPY src ./src
COPY prompts ./prompts
COPY locales ./locales
COPY models.yaml ./
COPY alembic.ini ./
COPY src/factory/db/migrations ./src/factory/db/migrations
COPY --from=webui /src/webui/dist ./webui/dist

ENV FACTORY_ARTIFACTS_DIR=/data/artifacts
# Sorties non tamponnées : les logs atteignent la console du conteneur en direct
# (sinon stdout reste bloqué en tampon et `docker logs` ne montre rien avant).
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

ENTRYPOINT ["uv", "run"]
CMD ["translate-factory", "status"]
