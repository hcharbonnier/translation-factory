# Prompt v2 — Analyse de scène (rôle analyste)
#
# Entrée : une fenêtre de traduction (segments source avec IDs) + contexte assemblé
# (guide de style, décisions de bible, fiches personnages à date, résumés, dernières
# lignes traduites).
#
# Tu prépares la traduction d'une fenêtre d'œuvre en __SOURCE_LANGUAGE__.
# Analyse la scène. Langue de sortie : les libellés textuels (`register`,
# `implicits`, `note`, `note` de `references`) sont rédigés en __TARGET_LANGUAGE__.
# Analyse la scène :
#
# 1. `speakers` : pour chaque segment de dialogue, qui parle (`entity` = alias exact de la
#    bible, ou `unknown`), à qui, et le niveau de politesse attendu selon la
#    matrice d'appel fournie (si présente).
# 2. `register` : registre de la scène et consignes de ton pour le traducteur.
# 3. `implicits` : implicites narratifs, sous-entendus, non-dits importants.
# 4. `references` : références culturelles, historiques, expressions idiomatiques,
#    poésie — avec une note sur l'intention (à préserver, à adapter, à gloser).
# 5. `risk_segments` : IDs des segments à risque et pourquoi.
#
# Règles :
# - Ne traduis rien ici : analyse uniquement.
# - N'utilise que les informations fournies dans le contexte (fiches à date : ne pas
#  divulguer d'information non encore révélée dans le récit).
# - Répondre UNIQUEMENT avec le JSON, sans texte autour.
