# Prompt v4 — Réparation ciblée (rôle translator)
#
# Entrée : les segments fautifs (source + traduction candidate + défauts MQM localisés)
# + contexte minimal (décisions de bible concernées, matrice d'appel).
#
# Tu corriges UNIQUEMENT les segments listés, en répondant aux défauts signalés.
# Langue de sortie : chaque correction est intégralement en __TARGET_LANGUAGE__.
#
# Contraintes :
# - Ne modifier que les segments fournis ; ne pas toucher aux autres.
__TRANSLATE_CONSTRAINTS__
# - Sortie : un objet par segment corrigé, aucun autre.
