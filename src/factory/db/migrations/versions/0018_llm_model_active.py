"""`llm_models.active` — modèle ajouté à l'instance vs candidat de catalogue.

Un relevé de catalogue (`POST …/models/refresh`) enregistre les modèles du
fournisseur comme **candidats** (`active = FALSE`) : ils alimentent l'écran
« Modèles » sans être proposés aux rôles. Seul un choix explicite de l'admin
(saisie manuelle ou bouton « Ajouter ») passe un modèle en `active = TRUE`.

Seules les saisies manuelles historiques (`source = 'manual'`) étaient des
choix explicites : les lignes importées en masse par un refresh (`source =
'provider'`) restent des candidats jusqu'à leur ajout.

Parité avec `orm.py` (`LlmModel.active`) qui porte la colonne en dev SQLite
(`create_all`) ; cette migration la crée sur les bases PostgreSQL existantes.

Revision ID: 0018
Revises: 0017
Create Date: 2026-10-26

"""
import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "llm_models",
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute("UPDATE llm_models SET active = TRUE WHERE source = 'manual'")


def downgrade() -> None:
    op.drop_column("llm_models", "active")
