# Prompt v4 — Réparation ciblée (rôle translator)
#
# Entrée : le même cadre que la passe de traduction — préfixe stable (consignes
# + guide de style + noyau de bible), bloc d'arc, entités présentes (décisions
# + matrice d'appel), continuité (résumé du chapitre précédent + dernières
# lignes traduites) — puis les segments à traiter (source + traduction candidate
# + défauts MQM localisés s'il y en a) avec leurs voisins directs.
#
# Tu traites UNIQUEMENT les segments listés, selon le but demandé par la
# consigne (corriger les défauts signalés, ou reformuler à fidélité égale),
# dans le respect du style, du registre et de la cohérence avec les voisins.
# Langue de sortie : chaque segment produit est intégralement en __TARGET_LANGUAGE__.
#
# Contraintes :
# - Ne modifier que les segments fournis ; ne pas toucher aux autres.
__POLITENESS_RULES__
__TRANSLATE_CONSTRAINTS__
# - Sortie : un objet par segment traité, aucun autre.
