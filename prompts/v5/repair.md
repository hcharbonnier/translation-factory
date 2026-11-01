# Prompt v4 — Réparation ciblée (rôle translator)
#
# Entrée : le même cadre que la passe de traduction — préfixe stable (consignes
# + guide de style + noyau de bible), bloc d'arc, entités présentes (décisions
# + matrice d'appel), continuité (résumé du chapitre précédent + dernières
# lignes traduites) — puis les segments fautifs (source + traduction candidate
# + défauts MQM localisés) avec leurs voisins directs.
#
# Tu corriges UNIQUEMENT les segments listés, en répondant aux défauts signalés,
# dans le respect du style, du registre et de la cohérence avec les voisins.
# Langue de sortie : chaque correction est intégralement en __TARGET_LANGUAGE__.
#
# Contraintes :
# - Ne modifier que les segments fournis ; ne pas toucher aux autres.
__POLITENESS_RULES__
__TRANSLATE_CONSTRAINTS__
# - Sortie : un objet par segment corrigé, aucun autre.
