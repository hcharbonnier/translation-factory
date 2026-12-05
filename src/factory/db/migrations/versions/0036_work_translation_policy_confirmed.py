"""Confirmation explicite de la politique de traduction, par oeuvre.

Colonne **nullable** sur `works.translation_policy_confirmed_at` :

- `NULL` : la politique n'a jamais ete confirmee par un utilisateur ; la
  pre-passe rappelle de la definir avant de lancer (avertissement cote webui).
- horodatage UTC : chaque `PUT /works/{id}/translation-policy` reussi pose la
  date courante, action explicite de l'utilisateur. Enregistrer les
  valeurs par defaut suffit : une politique par defaut confirmee ne declenche
  aucun avertissement.

La confirmation est une **metadonnee** : elle ne fait pas partie du JSON de
politique, de l'empreinte de politique, de l'empreinte de nommage de pre-passe
ni du `context_hash` de traduction. Elle n'invalide donc rien. Aucun backfill :
les oeuvres existantes restent non confirmees jusqu'a leur prochaine
enregistrement.

L'heritage de serie ne copie jamais cette date : un tome enfant demarre non
confirme pour que l'utilisateur relise et valide ses reglages (les decisions de
politique elles-memes continuent d'heriter).

Migration additive et reversible ; SQLite (mode dev) comme PostgreSQL.

Revision ID: 0036
Revises: 0034
Create Date: 2026-12-05

"""
import sqlalchemy as sa
from alembic import op

revision = "0036"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("works") as batch:
        batch.add_column(
            sa.Column(
                "translation_policy_confirmed_at",
                sa.DateTime(timezone=True),
                nullable=True,
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("works") as batch:
        batch.drop_column("translation_policy_confirmed_at")
