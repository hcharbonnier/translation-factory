"""Erreurs d'orchestration partagées (module autonome, sans dépendance).

`JobCanceled` est levée par le checkpoint de pause/arrêt entre deux unités de
travail. Elle vit ici (et non dans `manager`) pour être reconnue par les
pipelines de phases (`prepass.map`, `translation.pipeline`) sans créer de cycle
d'imports — une annulation n'est jamais un échec de chapitre.
"""

from __future__ import annotations


class JobCanceled(Exception):
    """Arrêt demandé : le job est annulé, l'unité en cours n'est pas coupée."""


class AuditIncomplete(Exception):
    """Audit terminé mais des écarts `blocking` restent non résolus.

    Un job d'audit ne doit jamais être marqué `done` dans cet état (constat
    w002 : 105 écarts `blocking` restants sur un job `done`). L'exception rend
    l'état final explicite (`failed`) et empêche l'enchaînement silencieux vers
    l'export.
    """


class NamingIncomplete(Exception):
    """Des entités `delta` restent non décidées après le routage automatique.

    Le namer (ou son repli) n'a pas tranché une partie du périmètre — forme
    vide, collision ou réponse muette. L'état est rendu explicite au lieu de
    laisser des entités silencieusement non décidées jusqu'à un job manuel.
    """


__all__ = ["AuditIncomplete", "JobCanceled", "NamingIncomplete"]
