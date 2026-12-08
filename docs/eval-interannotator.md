# Evaluation M6 : accord inter-annotateurs et statistiques MQM

Outillage **deterministe**, **sans LLM ni reseau** :

- `src/factory/evaluation/interannotator.py` : bibliotheque ;
- `scripts/eval/interannotator.py` : CLI d'accord inter-annotateurs ;
- `scripts/eval/mqm_stats.py` : CLI de statistiques de scores MQM ;
- `tests/eval/test_interannotator.py` : tests (valeurs connues, IC, strates,
  formats d'entree, CLI).

## 1. Accord inter-annotateurs

### 1.1 Entree JSONL (format long)

Une ligne par couple `(item, annotateur)` :

```json
{"item_id": "w1.c0001.p00001", "annotator": "alice", "label": "accepted", "is_witness": false}
{"item_id": "w1.c0001.p00001", "annotator": "bob", "label": "flagged", "is_witness": false}
```

- `item_id`, `annotator`, `label` : chaines non vides, identifiants stables ;
- `is_witness` : booleen optionnel (defaut `false`), **coherent par item** ;
- colonne inconnue refusee ; doublon `(item_id, annotator)` refuse ;
- une note manquante s'exprime par l'absence de ligne (pas de `label` null).

Les etiquettes MQM usuelles sont `accepted`, `flagged`, `repair`, mais toute
grille discrete est acceptee par l'outil.

### 1.2 Branchement au format existant

- `ratings_from_sheets({"alice": feuille_alice, "bob": feuille_bob})` convertit
  plusieurs feuilles aveugles remplies (`evaluation/annotation.py`, colonne
  `human`) ; les lignes sans decision humaine sont ignorees.
- `ratings_from_annotations("alice", jeu_calibrate)` convertit un jeu
  `evaluation/calibration.py` (un annotateur par appel).
- `is_witness=True` marque tous les items comme temoin ;
  `witness_items={"w1.c0001"}` ne marque que les IDs nommes.

### 1.3 Methodes

| Situation | Methode |
|---|---|
| 2 annotateurs | kappa de Cohen (`cohen_kappa`) |
| > 2 annotateurs, items complets | kappa de Fleiss (`fleiss_kappa`) |
| > 2 annotateurs, donnees manquantes | alpha nominal de Krippendorff (`krippendorff_alpha_nominal`) |
| `auto` | Cohen si 2 annotateurs, sinon Krippendorff |

`interannotator_agreement(..., method="auto")` rapporte :

- l'estimation globale ;
- les strates `witness` et `non_witness` ;
- chaque paire de Cohen (exploratoire pour > 2 annotateurs) ;
- les strates non mesurables (moins de deux annotateurs).

Kappa / alpha **indefini** (une seule classe observee, `pe == 1` ou
`D_e == 0`) vaut `None`, jamais 1. Les replicats bootstrap indefinis sont
comptes dans `n_skipped`.

### 1.4 Intervalle de confiance

Bootstrap par percentiles sur les **items** : re-echantillonnage avec remise,
`replicates` (defaut 2000), graine fixe derivee par strate / paire / metrique.
Les bornes sont `alpha / 2` et `1 - alpha / 2` (defaut 95 %). Deux executions
sur les memes fichiers produisent le meme rapport.

### 1.5 CLI

```bash
uv run python scripts/eval/interannotator.py \
    --ratings artifacts/annotations/ratings.jsonl \
    --output artifacts/interannotator/report.json

uv run python scripts/eval/interannotator.py \
    --sheet alice=artifacts/annotations/w1.alice.jsonl \
    --sheet bob=artifacts/annotations/w1.bob.jsonl \
    --witness \
    --method auto --seed 20261208 --replicates 2000
```

## 2. Statistiques de scores MQM

### 2.1 Entree JSONL

Une ligne par couple `(item, systeme)` :

```json
{"item_id": "w1.c0001.p00001", "system": "baseline", "score": 12.5, "is_witness": false}
{"item_id": "w1.c0001.p00001", "system": "candidate", "score": 9.0, "is_witness": false}
```

`system` peut designer un systeme de traduction, un bras d'ablation ou un
annotateur. `score` doit etre fini ; doublon `(item_id, system)` refuse ;
`is_witness` suit les memes regles que pour les etiquettes.

### 2.2 Mesures

`mqm_score_report(rows, system_a=..., system_b=...)` apparie les items sur
`item_id` et rapporte, globalement et par strate `is_witness` :

- moyenne, mediane, ecart-type et IC bootstrap par systeme ;
- difference appariee `system_b - system_a` : moyenne, mediane, ecart-type, IC ;
- tailles d'effet : `cohens_dz` (difference appariee) et correlation
  rang-biseriale appariee ;
- test du signe exact bilateral ;
- test de permutation par retournement de signe (graine fixe) ;
- comptes de manquants par systeme (jamais remplaces par zero) ;
- `ci_excludes_zero` : l'IC de la difference exclut-il zero ?

`cohens_dz` vaut `None` si l'ecart-type des differences est nul (aucune taille
d'effet finie n'est inventee). Les tests de permutation utilisent
`permutations` (defaut 2000).

### 2.3 CLI

```bash
uv run python scripts/eval/mqm_stats.py \
    --scores artifacts/annotations/scores.jsonl \
    --system-a baseline --system-b candidate \
    --output artifacts/mqm-stats/report.json
```

## 3. Determinisme et limites

- Aucune source d'aleatoire non controlee : seules des graines fixes et des
  tris d'IDs stables.
- Les sorties JSON sont ASCII, clefs triees, LF.
- Cohen exige exactement deux annotateurs ; Fleiss exige des items complets
  avec le meme nombre d'annotateurs ; Krippendorff accepte les manquants.
- Les IC bootstrap par percentiles sont approches pour de petits `n` ; les
  rapports exposent `n_units`, `n_defined` et `n_skipped` pour cette raison.
- Aucun appel LLM, aucun changement de pipeline, aucun seuil modifie.
