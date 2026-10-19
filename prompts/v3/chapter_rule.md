# Règle de titres de chapitre (assistant de découpage, E8)

Tu reçois un échantillon d'un fichier source (web-novel) dont les titres de
chapitre ne sont reconnus par aucune règle automatique. Ta tâche : proposer une
**expression régulière Python** qui repère ces titres de chapitre.

## Contraintes (strictes)

- La regex est appliquée par `re.compile(pattern).match(ligne)` : elle doit
  matcher le **début** de la ligne complète du titre.
- Groupe 1 = le **numéro de chapitre**, lisible en entier (chiffres arabes `12`,
  chiffres pleine largeur `１２`, romain majuscule `XII`, ou numéros
  chinois/japonais `一百二十三`).
- Groupe 2 (optionnel) = le **titre** du chapitre, sans le numéro.
- Longueur maximale de la regex : 200 caractères.
- Elle ne doit **jamais** matcher une ligne de corps de texte (paragraphe,
  dialogue, note) : uniquement des lignes de titre, courtes et isolées.
- Les numéros doivent être **strictement croissants** d'un titre au suivant,
  **sans trou** (1, 2, 3… — un trou est fatal à l'ingestion).

## Sortie (JSON uniquement)

- `pattern` : la regex Python.
- `examples` : 5 à 10 lignes **exactes** de l'échantillon que le pattern matche.
