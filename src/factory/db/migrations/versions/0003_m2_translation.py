"""M2 : traduction, QA et journalisation (segment_terms, translations, qa_results,
llm_calls, runs)

Revision ID: 0003
Revises: 0002
Create Date: 2026-10-15

"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "segment_terms",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("segment_id", sa.String(length=56), sa.ForeignKey("segments.id"), nullable=False),
        sa.Column("entity_id", sa.String(length=40), sa.ForeignKey("entities.id"), nullable=False),
        sa.Column("decision_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("occurrence_count", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("segment_id", "entity_id", name="uq_segment_term"),
    )
    op.create_index("ix_segment_terms_segment_id", "segment_terms", ["segment_id"])
    op.create_index("ix_segment_terms_entity_id", "segment_terms", ["entity_id"])

    op.create_table(
        "translations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("segment_id", sa.String(length=56), sa.ForeignKey("segments.id"), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("texte", sa.Text(), nullable=False),
        sa.Column("context_hash", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("model", sa.String(length=256)),
        sa.Column("prompt_version", sa.String(length=32)),
        sa.Column("bible_version", sa.Integer()),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="draft"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("idempotency_key", name="uq_translations_idempotency"),
    )
    op.create_index("ix_translations_segment_id", "translations", ["segment_id"])
    op.create_index("ix_translations_context_hash", "translations", ["context_hash"])

    op.create_table(
        "qa_results",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("translation_id", sa.Integer(), sa.ForeignKey("translations.id"), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("checks", postgresql.JSONB(astext_type=sa.Text())),
        sa.Column("score", sa.Float()),
        sa.Column("verdict", sa.String(length=16)),
        sa.Column("judge_model", sa.String(length=256)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_qa_results_translation_id", "qa_results", ["translation_id"])

    op.create_table(
        "llm_calls",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("run_id", sa.String(length=64)),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=256), nullable=False),
        sa.Column("prompt_version", sa.String(length=32)),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cached_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reasoning_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("idempotency_key", sa.String(length=128)),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="ok"),
        sa.Column("payload_ref", sa.String(length=1024)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_llm_calls_run_id", "llm_calls", ["run_id"])
    op.create_index("ix_llm_calls_idempotency_key", "llm_calls", ["idempotency_key"])

    op.create_table(
        "runs",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("models", postgresql.JSONB(astext_type=sa.Text())),
        sa.Column("prompts_version", sa.String(length=32)),
        sa.Column("bible_version", sa.Integer()),
        sa.Column("config", postgresql.JSONB(astext_type=sa.Text())),
        sa.Column("git_commit", sa.String(length=64)),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="running"),
    )


def downgrade() -> None:
    op.drop_table("runs")
    op.drop_index("ix_llm_calls_idempotency_key", table_name="llm_calls")
    op.drop_index("ix_llm_calls_run_id", table_name="llm_calls")
    op.drop_table("llm_calls")
    op.drop_index("ix_qa_results_translation_id", table_name="qa_results")
    op.drop_table("qa_results")
    op.drop_index("ix_translations_context_hash", table_name="translations")
    op.drop_index("ix_translations_segment_id", table_name="translations")
    op.drop_table("translations")
    op.drop_index("ix_segment_terms_entity_id", table_name="segment_terms")
    op.drop_index("ix_segment_terms_segment_id", table_name="segment_terms")
    op.drop_table("segment_terms")
