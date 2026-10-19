"""Erreurs d'orchestration partagées (module autonome, sans dépendance).

`JobCanceled` est levée par le checkpoint de pause/arrêt entre deux unités de
travail. Elle vit ici (et non dans `manager`) pour être reconnue par les
pipelines de phases (`prepass.map`, `translation.pipeline`) sans créer de cycle
d'imports — une annulation n'est jamais un échec de chapitre.
"""

from __future__ import annotations


class JobCanceled(Exception):
    """Arrêt demandé : le job est annulé, l'unité en cours n'est pas coupée."""


__all__ = ["JobCanceled"]
