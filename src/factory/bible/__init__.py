"""Bible : édition humaine versionnée et assistance synonymes (webui W3).

Invariant 2/6 : toute édition crée une **nouvelle version** (append-only,
`auteur="human"`) et déclenche l'invalidation des segments dépendants ;
invariant 9 : la provenance complète est conservée (historique + diffs).
"""
