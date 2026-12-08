# Rapport - revalidation du juge v9 (architecture un modele, correctifs recents)

- Unite : `judge-revalidation`
- Branche : `eval/judge-revalidation-v9`
- Date d'execution : 2026-12-08 (UTC)
- Autorisation operateur : 2026-12-08, revalidation du juge dans l'architecture
  "un modele pour tous les roles", depense dans le credit OpenRouter existant.
  Plafonds durs : 300 appels de juge et 10 USD au total.
- Pre-enregistrement : `docs/preregistration-judge-revalidation-v9.md`, commit
  `366a2d3`; amendement (accord segmentaire primaire) commit `f27d2ec`, tous
  deux anterieurs au premier appel LLM.
- Aucun code juge, prompt, seuil, configuration ou production n'a ete modifie.
  v8 et v8.1 n'ont pas ete rejoues.

## 1. Contexte d'execution

La machine `ai` (<ai-host>) etait injoignable le 2026-12-08 (ssh en
timeout, ping "hote de destination introuvable"). L'execution a donc eu lieu
localement, sur une copie en lecture seule du dernier instantane pilote
`pilot.db` (2026-12-02), avec le code du depot et la configuration lue dans la
copie :

- juge : `deepseek/deepseek-v4.1-flash-1017`, `thinking:off`,
  `max_token=32768`, `output:json_schema`, temperature 0, 3 passes ;
- prompt : `prompts/v5/judge.md` ;
- analyste de scene : `xiaomi/mimo-v2.6-pro` (appels de contexte) ;
- traducteurs de l'echantillon : glm/mimo/gemini, pas deepseek.

Cette deviation est une limite majeure : la production du 2026-12-08 n'a pas
ete verifiee, et l'echantillon n'est pas auto-traduit par le modele unique. Le
biais d'auto-preference de l'architecture "un seul modele" n'est donc pas
entierement exerce.

## 2. Echantillon gele

Douze fenetres, 564 segments publies :

| Oeuvre | Chapitres | Segments |
|---|---|---:|
| wpilot | 3, 4, 6, 11, 12, 13, 16, 18, 20 | 421 |
| wwitness | 1, 2, 3 | 143 |

La regle de selection (hash `sha256("judge-revalidation-v9|wpilot|<index>")`,
9 premiers, plus tous les chapitres wwitness) a ete figee avant tout appel.
Identifiants exacts : `wpilot.c0003`, `c0004`, `c0006`, `c0011`, `c0012`,
`c0013`, `c0016`, `c0018`, `c0020` ; `wwitness.c0001`, `c0002`, `c0003`.

## 3. Commandes exactes

Copie de travail et analyse (aucune ecriture dans la source) :

```
cp pilot.db /tmp/judge-revalidation/pilot-before.db
cp pilot.db /tmp/judge-revalidation/pilot-run.db
python3 scripts/eval/judge_revalidation.py provenance \
  --db pilot.db --out /tmp/judge-revalidation/provenance-before.json
```

Re-jugement avec l'outil existant, sur la copie, apres suppression des seules
lignes `llm_calls` du role `judge` de la copie pour forcer de vrais appels
(le cache d'idempotence du pilote aurait sinon rejoue les verdicts) :

```
set -a; source <(sed 's/\r$//' .env); set +a
export FACTORY_DB_URL='sqlite+aiosqlite:////tmp/judge-revalidation/pilot-run.db'
export FACTORY_PROMPTS_DIR='<worktree>/prompts'
export FACTORY_ARTIFACTS_DIR='<main-repo>/artifacts'
export FACTORY_BUDGET_USD=10
translate-factory rejudge wpilot --chapters 3,4,6,11,12,13,16,18,20
translate-factory rejudge wwitness --chapters 1,2,3
python3 scripts/eval/judge_revalidation.py compare \
  --before /tmp/judge-revalidation/pilot-before.db \
  --after /tmp/judge-revalidation/pilot-run.db \
  --out /tmp/judge-revalidation/compare.json
```

Aucune cle, aucun secret, aucun texte brut d'histoire n'est imprime ni commite.
Les sorties detaillees (JSON) restent dans `/tmp/judge-revalidation/`.

## 4. Appels et cout

| Role | Appels | Statut | Cout USD |
|---|---:|---|---:|
| judge | 78 | 78 ok, 0 erreur | 0,053947 |
| analyst | 12 | 12 ok | 0,110621 |
| total | 90 | 90 ok | 0,164568 |

Les 78 appels de juge comprennent 54 passes (18 lots x 3 passes) et 24 appels
de confirmation (defauts hors majorite), inferes du total. Plafonds : 78/300
appels de juge et 0,164568/10 USD. Aucun 402, aucun arret de plafond.

## 5. Metriques

### 5.1 Succes par passe

| Population | Passes | Vides | Lots 3/3 | Paires QA 3/3 | Confiance moyenne |
|---|---:|---:|---:|---:|---:|
| Provenance globale (avant) | 531 | 0 | 149/149 | 48/48 | 0,849 |
| Echantillon avant (juge qwen) | 84 | 0 | 28/28 | 12/12 | 0,800 |
| Echantillon apres (juge deepseek) | 54 | 0 | 18/18 | 12/12 | 0,813 |

Provenance globale avant : 8 353 appels juge `ok`, 261 `error`, soit 96,97 %
de succes par appel. Le run v9 est a 78/78 appels juge `ok` (100 %, IC95
Wilson [0,953 ; 1,000]) et 54/54 passes presentes (IC95 [0,934 ; 1,000]).
Les 48/48 de la provenance globale sont des paires QA (48 lignes juge), pas
48 chapitres distincts ; le libelle est explicite pour eviter la confusion.

### 5.2 Accord avec les controles deterministes

Le niveau fenetre est **tautologique** dans la base : `qa_results.verdict` est
la decision de routage partagee par la ligne deterministe et la ligne juge, pas
le verdict independant du juge. Il est rapporte pour memoire, pas comme preuve.
Le niveau segment est la metrique primaire figee.

| Niveau segment, `major+` | Avant (qwen) | Apres (deepseek) |
|---|---:|---:|
| Segments deterministes bloquants | 33 | 13 |
| Segments juge `major+` | 29 | 51 |
| TP / FP / FN / TN | 4 / 25 / 29 / 506 | 5 / 46 / 8 / 505 |
| Precision | 0,138 | 0,098 (IC95 [0,043 ; 0,210]) |
| Rappel | 0,121 | 0,385 (IC95 [0,177 ; 0,645]) |
| F1 | 0,129 | 0,156 |

Toutes severites confondues, apres : precision 0,050, rappel 0,462, F1 0,091
(TP 6, FP 113, FN 7, TN 438). Le juge signale donc beaucoup plus de segments
que les controles deterministes, et rate encore 8 des 13 segments bloquants
deterministes. Ces 8 faux negatifs sont : `wpilot.c0011.p00017`,
`wpilot.c0011.p00038`, `wpilot.c0012.p00011`, `wpilot.c0012.p00012`,
`wwitness.c0001.p00001`, `wwitness.c0001.p00005`, `wwitness.c0001.p00045`,
`wwitness.c0003.p00036`. Les 5 vrais positifs sont :
`wpilot.c0004.p00017`, `wpilot.c0011.p00015`, `wwitness.c0001.p00006`,
`wwitness.c0001.p00012`, `wwitness.c0001.p00065`. Les 46 faux positifs
`major+` sont listes dans `docs/judge-revalidation-v9-fp-fn.json`
(identifiants seuls, sans texte).

Cette lecture doit rester prudente : les controles deterministes ne sont pas
une verite humaine et couvrent surtout des defauts mecaniques (nombres, noms,
alignement, script residuel) que le juge semantique ne classe pas
necessairement en `major+`. Une precision basse contre cette reference mesure
un recouvrement, pas la qualite editoriale absolue.

### 5.3 Stabilite inter-passes

| Indicateur | Avant | Apres |
|---|---:|---:|
| Lots avec passes | 28 | 18 |
| Unanimite `major+` | 17/28 = 0,607 | 16/18 = 0,889 (IC95 [0,672 ; 0,969]) |
| Etendue du nombre d'issues <= 2 | 0,357 | 0,556 |
| Etendue moyenne du nombre d'issues | 3,179 | 3,944 |
| Jaccard moyen des issues | 0,267 | 0,351 |

Les passes s'accordent mieux sur la **presence** d'un defaut `major+` (0,889)
que sur le **nombre exact** d'issues (etendue moyenne 3,944, seulement 55,6 %
des lots a une etendue <= 2). L'hypothese H2 est partiellement soutenue : la
presence est stable, le comptage ne l'est pas.

### 5.4 Biais de longueur

| Indicateur | Avant | Apres |
|---|---:|---:|
| Spearman fenetre score / ratio longueur | 0,231 | -0,217 |
| Delta |rho| contre l'historique | - | 0,014 |
| Point-biserial segmentaire `major+` / ratio (n=564) | -0,032 | -0,019 |

Avec 12 fenetres, aucune correlation n'est significative (|rho| < 0,30,
p > 0,4 approx.). Le changement de signe n'est pas materiel ; aucun biais de
longueur exploitable n'est detecte. Le point-biserial est calcule sur les 564
segments uniques (pas de duplication par paire de chapitre).

### 5.5 Comparaison au juge historique

Six fenetres sur douze changent de verdict entre l'ancienne paire et la
nouvelle. Dans les six cas, le verdict deterministe change aussi : la paire
historique etait attachee a une traduction devenue `superseded`, alors que la
nouvelle paire est attachee a la traduction publiee courante. Ces changements
ne mesurent donc pas la stabilite du juge seul ; ils mesurent un changement
d'ancre de QA et de texte publie. Ils sont rapportes, pas interpretes comme une
derive du juge.

## 6. Verdict

**Verdict global : INCONCLUSIF.**

- Le juge est **operationnellement sain** : 78/78 appels `ok`, 54/54 passes
  presentes, 18/18 lots 3/3, 12/12 fenetres 3/3, aucune passe vide, aucune
  troncature non recuperee, aucun 402, cout 0,165 USD.
- La stabilite de presence `major+` est bonne (0,889) ; le biais de longueur
  n'est pas materiel.
- La regle gelee declenche toutefois sa clause **non valide** sur la precision
  segmentaire `major+` : 0,098 < 0,10. La marge est de 0,002 et l'IC95
  [0,043 ; 0,210] traverse la zone grise. Le rappel (0,385) et le F1 (0,156)
  restent au-dessus des seuils de non-validite, mais sous les seuils de
  validation (0,30 de precision et de F1).
- La reference deterministe n'etant pas une verite humaine, l'accord mesure la
  complementarite operationnelle, pas la qualite editoriale. Le resultat ne
  permet pas de conclure a une regression du juge, ni de le valider comme
  indicateur autonome.

Application exacte de la regle gelee : le point estime (0,098) declenche la
clause **non valide** (precision < 0,10). L'IC95 Wilson [0,043 ; 0,210]
traverse la zone grise (0,10 a 0,30) et la reference n'est pas une verite
humaine ; la clause **inconclusif** ("metriques dans la zone grise") est donc
appliquee a l'incertitude de la metrique, pas au seul point estime. Aucune
hypothese, aucun seuil et aucune regle n'ont ete modifies apres le run. Le
verdict ne surclasse pas le resultat : il ne valide pas le juge et ne conclut
pas a une regression.

Conclusion pratique : maintenir le juge en **avis consultatif** (D-J27/D-J30),
ne pas l'utiliser comme porte de reparation automatique, et ne rien regler sur
la base de ce run. J9/R1 restent ouverts.

## 7. Limites

1. `ai` injoignable : execution sur un instantane local du 2026-12-02, pas sur
   la production du 2026-12-08 ; configuration de production non verifiee.
2. Echantillon de 12 fenetres, 564 segments ; IC larges, puissance faible.
3. Echantillon non auto-traduit par le modele unique ; le biais
   d'auto-preference n'est pas exerce.
4. La paire historique est partiellement attachee a des traductions
   `superseded` ; la comparaison avant/apres est confondue par le changement
   d'ancre et par le changement de modele juge (qwen vers deepseek).
5. Les controles deterministes ne sont pas une verite humaine ; precision et
   rappel contre cette reference ne mesurent pas la qualite editoriale.
6. Le verdict fenetre persiste est la decision de routage, pas le verdict
   independant du juge ; le niveau fenetre ne peut pas servir de preuve
   d'accord.
7. Le cache d'idempotence du pilote a ete vide uniquement dans la copie
   temporaire pour forcer de vrais appels ; la source n'a pas ete modifiee.
   Les 78 appels de juge sont donc de vrais appels reseau, pas des rejeux.

## 8. Prochaines etapes recommandees (sans execution dans cette unite)

1. Reexecuter le meme protocole sur `ai`, avec la configuration de production
   exacte du 2026-12-08 et un echantillon auto-traduit par le modele unique,
   pour mesurer le biais d'auto-preference.
2. Constituer un petit jeu annote humainement (par segment, MQM) pour remplacer
   les controles deterministes comme reference de precision et de rappel.
3. Si l'operateur veut une porte de qualite, pre-enregistrer une nouvelle
   experience avec des seuils adaptes a la complementarite
   juge/deterministe, pas une precision brute contre les seuls checks
   mecaniques.
4. Investiguer, sans la corriger ici, la persistance de `qa_results.verdict`
   identique pour les deux lignes : elle empeche de mesurer l'accord
   juge/deterministe au niveau fenetre.

## 9. Fichiers et integration

- Pre-enregistrement : `docs/preregistration-judge-revalidation-v9.md`
  (commits `366a2d3`, `f27d2ec`).
- Script d'analyse en lecture seule : `scripts/eval/judge_revalidation.py`
  (commit `8e1a177`), tests `tests/unit/test_judge_revalidation.py`.
- Ce rapport : `docs/rapport-judge-revalidation-v9.md`.
- Liste bornee des vrais positifs, faux positifs et faux negatifs `major+` :
  `docs/judge-revalidation-v9-fp-fn.json` (identifiants seuls, sans texte).
- Aucun merge, aucun changement de branche, aucune ecriture dans `main`,
  `master` ou `litellm`, aucune modification de production.

## 10. Revue attempt 2 : constats et correctifs

- **Ordre des commits** : pre-enregistrement `366a2d3` a 13:47:37+01:00
  (12:47 UTC), amendement `f27d2ec` a 13:53:19+01:00 (12:53 UTC), script
  d'analyse `8e1a177` a 13:56:04+01:00 (12:56 UTC). Le premier appel juge est
  date de 13:05:13 UTC dans `llm_calls`, soit apres les trois commits. Aucune
  hypothese ni regle de decision n'a ete editee apres le premier appel.
- **Gel de l'echantillon** : la regle de hash figure dans le pre-enregistrement
  et `select_sample` la reproduit ; la liste des 12 fenetres etait figee avant
  les appels.
- **Cache** : la source `pilot.db` conserve 8 614 lignes `llm_calls` de role
  `judge` (inchangee). Seule la copie `/tmp/judge-revalidation/pilot-run.db` a
  ete videe de ses lignes juge, puis a recu 78 vrais appels.
- **Defaut de metrique corrige** : `length_bias` repetait l'univers des 564
  segments pour chaque paire de chapitre (6768 observations). Il itere
  desormais les segments de la fenetre concernee ; le point-biserial corrige
  est -0,032 (avant) et -0,019 (apres).
- **Clarification** : les champs de `per_pass_stats` sont renommes en
  `qa_rows_*` (48 paires QA globales, pas 48 chapitres) ; le regroupement des
  passes inclut `batching_key` ; `window_pairs` et `chapter_pairs` excluent les
  traductions `superseded`.
- **IC reproductibles** : `wilson_interval` est dans le script et les IC de
  precision, rappel, couverture et unanimite sont dans la sortie JSON.
- **Tests ajoutes** : intervalle de Wilson, passe vide, passe unique, lot
  unanimement `major+` contre lot partage, absence de positifs deterministes,
  lignes manquantes, QA sur traduction `superseded`, absence de duplication du
  biais de longueur. Total : 12 tests.
- **Verdict inchange** : INCONCLUSIF, avec application explicite de la clause
  non-valide au point estime et de la clause zone grise a l'IC95. Aucun reglage
  du juge, aucun changement de seuil, aucun rejeu v8/v8.1.
- **Verification** : `/tmp/tf-venv/bin/python -m pytest -q
  tests/unit/test_judge_revalidation.py` (12 passed),
  `/tmp/tf-venv/bin/ruff check scripts/eval/judge_revalidation.py
  tests/unit/test_judge_revalidation.py` (clean),
  `/tmp/tf-venv/bin/mypy scripts/eval/judge_revalidation.py` (clean).
