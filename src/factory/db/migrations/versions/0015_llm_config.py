"""Migration de la configuration LLM vers la base - tables `llm_backends`,
`llm_models`, `llm_roles`, `app_settings`, `llm_config_versions`.

La configuration LLM quitte `models.yaml` / `.env` pour la base (D-M1) : la
webui est le seul editeur, la base est la source de verite. Les secrets sont
chiffres au repos (D-M3) ; la version de configuration est un compteur
applicatif (D-M4). Sans restore (D-M19) : `llm_config_versions` est un
journal d'audit.

Revision ID: 0015
Revises: 0014
Create Date: 2026-10-25

"""
import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "llm_backends",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("base_url", sa.String(length=512), nullable=False),
        sa.Column("protocol", sa.String(length=32), nullable=False),
        sa.Column("api_key_enc", sa.Text(), nullable=True),
        sa.Column("key_hint", sa.String(length=8), nullable=True),
        sa.Column("key_cipher_id", sa.String(length=16), nullable=True),
        sa.Column("extra_headers", sa.JSON(), nullable=True),
        sa.Column("timeout_s", sa.Float(), nullable=False, server_default="600"),
        sa.Column("max_concurrency", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="uq_llm_backends_name"),
    )
    op.create_table(
        "llm_models",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("backend_id", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=256), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("context_window", sa.Integer(), nullable=True),
        sa.Column("supports_structured_output", sa.Boolean(), nullable=True),
        sa.Column("reasoning_options", sa.JSON(), nullable=True),
        sa.Column("thinking", sa.Boolean(), nullable=True),
        sa.Column("reasoning_effort", sa.String(length=16), nullable=True),
        sa.Column("reasoning_budget", sa.Integer(), nullable=True),
        sa.Column("raw", sa.JSON(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["backend_id"], ["llm_backends.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("backend_id", "model_name", name="uq_llm_models_backend_model"),
    )
    op.create_index("ix_llm_models_backend_id", "llm_models", ["backend_id"], unique=False)
    op.create_table(
        "llm_roles",
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("backend_id", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=256), nullable=False),
        sa.Column("max_token", sa.Integer(), nullable=True),
        sa.Column("effort_ladder", sa.JSON(), nullable=True),
        sa.Column("output_mode", sa.String(length=16), nullable=False, server_default="tool_call"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["backend_id"], ["llm_backends.id"]),
        sa.PrimaryKeyConstraint("role"),
    )
    op.create_index("ix_llm_roles_backend_id", "llm_roles", ["backend_id"], unique=False)
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_table(
        "llm_config_versions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("changed_by", sa.Integer(), nullable=True),
        sa.Column("reason", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("version", name="uq_llm_config_versions_version"),
    )
    op.create_index("ix_llm_config_versions_version", "llm_config_versions", ["version"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_llm_config_versions_version", table_name="llm_config_versions")
    op.drop_table("llm_config_versions")
    op.drop_table("app_settings")
    op.drop_index("ix_llm_roles_backend_id", table_name="llm_roles")
    op.drop_table("llm_roles")
    op.drop_index("ix_llm_models_backend_id", table_name="llm_models")
    op.drop_table("llm_models")
    op.drop_table("llm_backends")

