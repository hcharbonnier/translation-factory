FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN pip install uv && uv sync --frozen --no-dev

COPY src ./src
COPY prompts ./prompts
COPY models.yaml ./
COPY alembic.ini ./
COPY src/factory/db/migrations ./src/factory/db/migrations

ENV FACTORY_ARTIFACTS_DIR=/data/artifacts

ENTRYPOINT ["uv", "run"]
CMD ["translate-factory", "status"]
