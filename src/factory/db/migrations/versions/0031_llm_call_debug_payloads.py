"""Journal LLM : payloads de debug opt-in (reglage `llm_debug_payloads`).

Colonnes **nullables**, sans backfill : rien n'est ecrit tant que l'operateur
n'active pas le reglage dans « Reglages ». On stocke le corps de requete
effectivement envoye (JSON), le texte de reponse (ou le texte d'erreur), leurs
tailles en octets UTF-8 et les leviers de raisonnement utilises.

Migration additive et reversible ; SQLite (mode dev) comme PostgreSQL.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-02

"""
import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("llm_calls") as batch:
        batch.add_column(sa.Column("request_payload", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("response_payload", sa.Text(), nullable=True))
        batch.add_column(sa.Column("request_bytes", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("response_bytes", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("thinking", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("llm_calls") as batch:
        batch.drop_column("thinking")
        batch.drop_column("response_bytes")
        batch.drop_column("request_bytes")
        batch.drop_column("response_payload")
        batch.drop_column("request_payload")
