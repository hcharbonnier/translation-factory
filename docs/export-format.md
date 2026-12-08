# Format d'export EPUB + JSONL

Document de référence du format produit par `translate-factory export` (M5, E-7,
registre V11). L'export est **déterministe et hors LLM** : il reconstruit depuis
l'IR persistée, applique la typographie du profil de langue cible et ne dépend
d'aucun appel modèle.

## Fichiers produits

Pour une œuvre `work_id` et un répertoire de sortie `out` :

- `out/<work_id>.epub` : EPUB 3 reconstruit.
- `out/<work_id>.jsonl` : alignement bilingue, une ligne JSON par segment publié.

`translate-factory export <work_id> --jsonl-only` écrit uniquement le JSONL.
Sans cette option, les deux fichiers sont produits.

## Structure de l'EPUB

- Un fichier XHTML par chapitre **rendu**, nommé `chapter_<index:04d>.xhtml`
  (index de chapitre sur 4 chiffres). Un chapitre est rendu s'il possède au
  moins un segment de corps publié (`accepted` ou `flagged`) hors titre. Un
  chapitre dont seul le titre est traduit est exclu de l'EPUB et du JSONL.
- Ancres stables :
  - section du chapitre : `id="chapter-<index:04d>"` (par exemple
    `chapter-0001`) ;
  - titre de chapitre : `id="<segment_id>"` du segment `title` quand il est
    publié, sinon l'ancre de section ;
  - chaque paragraphe de corps : `id="<segment_id>"` (par exemple
    `w1.c0001.p00002`).
- Les identifiants de segments sont ceux de l'IR, générés à l'ingestion et
  jamais dérivés du texte.
- La table des matières (`nav.xhtml` et `toc.ncx`) est hiérarchique :
  - niveau 1 : chaque arc nommé, qui correspond à un volume ou une partie
    lorsqu'un en-tête de volume a ouvert l'arc (`Volume 1`, `Partie 2`, etc.).
    Un arc sans nom utilise le repli `#<index>` ;
  - niveau 2 : les chapitres de l'arc, dans l'ordre de lecture ;
  - annexes : glossaire et notes restent au niveau 1, hors sections d'arc ;
  - chapitres hors de toute tranche d'arc : niveau 1.
- Chaque entrée de chapitre pointe vers l'ancre de section stable
  (`chapter_0001.xhtml#chapter-0001`). Les annexes pointent vers
  `glossaire.xhtml#glossary` et `notes.xhtml#notes`.
- Les libellés de chapitre, glossaire et notes viennent du profil de langue
  cible (`chapter_label`, `glossary_label`, `notes_label`), avec les replis
  documentés dans `factory/languages.py`.

## JSONL

### Encodage et ordre

- UTF-8, fins de ligne LF, un objet JSON par ligne, `ensure_ascii=False`.
- Ordre canonique : `chapter` croissant, puis `segment` croissant, puis `id`
  croissant (tie-break final). L'ordre est appliqué à l'écriture ; il ne dépend
  pas de l'ordre des lignes SQL.
- Seuls les chapitres rendus dans l'EPUB sont exportés : chaque `anchor` pointe
  vers un fichier et un id réellement présents.
- Une ré-exportation à partir de la même IR produit un fichier identique octet
  pour octet.

### Compatibilité

Le schéma est additif : les champs historiques (`id`, `chapter`, `segment`,
`type`, `source`, `target`, `context_hash`, `model`, `status`, `author`) gardent
leur nom et leur sens. `schema`, `arc`, `arc_name` et `anchor` sont de nouveaux
champs ; un lecteur qui ignore les champs inconnus reste compatible. Un lecteur
strict doit vérifier `schema` avant de supposer la présence des champs
additionnels.

### Schéma versionné

Version courante : `translation-factory/export-jsonl/v1`, portée par le champ
`schema` de chaque ligne. Les champs sont sérialisés dans cet ordre :

| Champ | Type | Description |
|---|---|---|
| `schema` | string | Version du schéma (`translation-factory/export-jsonl/v1`). |
| `id` | string | ID stable du segment (`w<oeuvre>.c<chapitre>.p<index>`). |
| `chapter` | int | Index du chapitre dans l'œuvre. |
| `segment` | int | Index du segment dans le chapitre. |
| `type` | string | `dialogue`, `narration`, `poem`, `system`, `author_note` ou `title`. |
| `arc` | int \| null | Index de l'arc/volume contenant le chapitre, sinon `null`. |
| `arc_name` | string \| null | Nom de l'arc/volume, sinon `null`. |
| `anchor` | string | Lien stable `chapter_<index>.xhtml#<segment_id>`. |
| `source` | string | Texte source net (balisage inline retiré, espaces normalisés). |
| `target` | string | Texte cible typographié, net. |
| `context_hash` | string \| null | Empreinte du contexte de traduction publié. |
| `model` | string \| null | Modèle de la tentative publiée. |
| `status` | string | `accepted` ou `flagged`. |
| `author` | string | `human` pour une édition humaine, sinon `machine`. |

Le texte source et cible est nettoyé avant sérialisation : les balises inline
`<i>`, `<b>`, `</i>`, `</b>` et `<br/>` sont remplacées par une espace, puis les
suites d'espaces sont réduites. La typographie (guillemets, espaces insécables)
est appliquée à `target` par le profil de langue cible.

### Échappement

`json.dumps` échappe les guillemets, les barres obliques inverses, les sauts de
ligne et les caractères de contrôle. Une ligne JSONL ne contient donc jamais de
saut de ligne brut. Les caractères non ASCII restent lisibles (`ensure_ascii`
désactivé).

Exemple de ligne (champs repliés pour la lisibilité) :

```json
{"schema": "translation-factory/export-jsonl/v1", "id": "w1.c0001.p00002", "chapter": 1, "segment": 2, "type": "dialogue", "arc": 1, "arc_name": "Volume 1", "anchor": "chapter_0001.xhtml#w1.c0001.p00002", "source": "...", "target": "...", "context_hash": "...", "model": "...", "status": "accepted", "author": "machine"}
```

## Idempotence et déterminisme

- Aucun appel LLM n'est effectué par l'export.
- La sélection de la traduction finale est la tentative la plus haute parmi
  `accepted` / `flagged`, avec tie-break `(attempt, id)`.
- Les noms de fichiers, IDs d'items EPUB et ancres sont dérivés des index et IDs
  stables, jamais du texte.
- L'archive EPUB est réécrite avec un horodatage fixe, `mimetype` en premier et
  non compressé, membres triés par nom : deux exports de la même IR sont
  identiques octet pour octet.
- Les compteurs retournés par `build_epub` (`chapter_count`, `segment_count`)
  reflètent exactement le contenu rendu.

## Tests

- `tests/integration/test_m5.py` : validité EPUB, TOC hiérarchique, ancres,
  schéma JSONL, ordre, idempotence, export JSONL seul.
- `tests/unit/test_export_jsonl.py` : schéma, ordre stable, ancres, nettoyage,
  échappement, chapitres titre-seul exclus.
