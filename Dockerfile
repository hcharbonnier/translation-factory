FROM node:22-alpine AS webui
WORKDIR /src/webui
COPY webui/package*.json ./
RUN npm ci
COPY webui/ ./
RUN npm run build

FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN pip install uv && uv sync --frozen --no-dev

COPY src ./src
COPY prompts ./prompts
COPY models.yaml ./
COPY alembic.ini ./
COPY src/factory/db/migrations ./src/factory/db/migrations
COPY --from=webui /src/webui/dist ./webui/dist

ENV FACTORY_ARTIFACTS_DIR=/data/artifacts

EXPOSE 8000

ENTRYPOINT ["uv", "run"]
CMD ["translate-factory", "status"]
