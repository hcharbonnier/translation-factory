# Rapport — parallélisme des appels LLM

**Date** : 20/10/2026 · **Statut** : correctifs appliqués (§4) — suite de l'inventaire

## 1. Constat de départ

`FACTORY_LLM_MAX_CONCURRENCY=10` ne change rien pendant la phase de revue de la
pré-passe : une seule requête part à la fois.

**Explication** : cette variable ne crée pas de parallélisme, elle ne fait que
**plafonner** les requêtes en vol (`llm/gateway.py:570-575`, sémaphore partagé
construit dans `llm/factory.py:39`, `orchestration/manager.py:77`,
`temporal/app.py:62`). Les appels étant émis un par un dans des boucles
`for ... await`, le sémaphore n'est jamais saturé et la variable devient
invisible. Le plafond ne se manifeste que sur les sites réellement
concurrents (map de la pré-passe, arcs Temporal).

Deuxième constat : la concurrence effective du map lui-même n'est pas pilotée
par `FACTORY_LLM_MAX_CONCURRENCY` mais par un paramètre `concurrency` distinct
(défaut **4**, `prepass/pipeline.py:62`, `orchestration/stages.py:181`), sans
lien avec la config. Le plafond (`FACTORY_LLM_MAX_CONCURRENCY`) et le
parallélisme de phase (`concurrency`) sont deux notions différentes :
le premier est un **plafond global**, le second un **nombre de tâches lancées**.

## 2. Inventaire — tous les sites d'appels LLM

Sites d'appels : `gateway.complete` / `gateway.complete_text` (18 occurrences
dans `src/`), plus les chemins Batch API (`llm/batch.py`).

### 2.1 Séquentiels — à corriger

| # | Site | Boucle | Volume d'appels | Indépendants ? |
|---|---|---|---|---|
| 1 | `prepass/review.py:208` `_judge` — lots de relecture | `for` séquentiel | `TOP_N/JUDGE_CHUNK` = 200/40 = **5 appels** | oui (clé par lot) |
| 2 | `prepass/review.py:152` — arbitrage des désaccords (conseil) | `for` séquentiel | 1 appel par désaccord (≤ 200) | oui (clé par entité) |
| 3 | `prepass/summaries.py:264` `build_arc_summaries` — pliage par arc | `for` séquentiel | 1 pliage (multi-niveaux) par arc | oui entre arcs |
| 4 | `prepass/summaries.py:171` `_fold` — chunks d'un même niveau de pliage | `for` séquentiel | `CHUNK=20` entrées/appel | oui **au sein d'un niveau** (barrière entre niveaux) |
| 5 | `prepass/reduce.py:249` `resolve_variants` — validation des variantes | `for` séquentiel | jusqu'à `_MAX_VARIANT_VALIDATIONS=100` | oui (clé par paire) |
| 6 | `prepass/reduce.py:332` `resolve_entities` → `_validate_type` | `for` séquentiel | 1 appel par groupe à types conflictuels | oui (clé par groupe) |
| 7 | `qa/judge.py:229` `judge_window` — passes du juge MQM | `for` séquentiel | **3 passes** (défaut) ou **10** (mode renforcé) | oui (clé par passe) |
| 8 | `evaluation/contamination.py:222` `run_contamination_probe` — sondes | `for` séquentiel | 5 appels/segment (3 traductions + 2 jugements) | oui par segment |
| 9 | `translation/pipeline.py:595` `run_translation` — boucle de chapitres (chemin CLI/manager) | `for` séquentiel | 1 chapitre = scène + traduction + juge + réparations | **non** (continuité, voir §2.3) — mais les **arcs** sont indépendants entre eux |
| 10 | `translation/pipeline.py:661` `retranslate_segments` — réparation ciblée | `for` séquentiel | 1 appel `repair_window` par chapitre concerné | **non** (même contrainte de continuité) |

### 2.2 Appels unitaires — rien à paralléliser

| Site | Contexte |
|---|---|
| `prepass/style_guide.py:84` | un seul appel (guide de style) |
| `bible/synonyms.py:86` `suggest_synonyms` | 1 appel par requête HTTP (webui) |
| `ingestion/suggest.py:253` `suggest_chapter_rule` | 1 appel par requête HTTP (webui/CLI) |
| `web/routers/llm.py:80` | appel de test (diagnostic) |
| `translation/scene.py:73`, `translation/translator.py:87`, `translation/repair.py:189` | unitaires, pilotés par les boucles 7/9/10 |

### 2.3 Séquentiels **volontairement** — dépendances, ne pas toucher

| Site | Contrainte |
|---|---|
| `translation/pipeline.py:446` `while` de réparation | chaque ronde dépend du QA de la précédente (max `MAX_REPAIR_ATTEMPTS=2`) |
| `temporal/arc_workflow.py:22` — chapitres d'un arc (Temporel) | continuité : `_last_translated(..., 3)` (`pipeline.py:371`) injecte la fin du chapitre précédent dans le contexte (invariant 3) — le chapitre N+1 dépend des traductions de N |
| `temporal/activities/audit.py:43` `seam_activity` | idem (re-traduction des coutures, même continuité) |
| `prepass/summaries.py:197` pliage final de `_fold` | dépend des chunks du niveau précédent |
| `prepass/summaries.py:286` `build_work_summary` | dépend de tous les résumés d'arc |

### 2.4 Déjà parallélisé — référence

| Site | Mécanisme |
|---|---|
| `prepass/map.py:217-261` `map_work` | `asyncio.Semaphore(concurrency)` + `asyncio.gather` + **une session DB par tâche** (`session_factory()`, `map.py:223`) — modèle à suivre |
| `temporal/book_workflow.py:84-94` | arcs en parallèle par lots (`arc_concurrency`, défaut `config.py:47`) |
| Chemin Batch API (`llm/batch.py`, `map_work_batch`) | parallélisme côté fournisseur |

## 3. Solutions proposées

### 3.1 Pattern standard (identique à `map_work`)

Pour chaque boucle de la §2.1 :

```python
sem = asyncio.Semaphore(parallelism)   # parallélisme de phase ; le plafond
                                       # global reste celui de la passerelle

async def _one(item):
    async with sem, session_factory() as session:
        result, _call = await gateway.complete(session=session, ...)
        await session.commit()
        return result

results = await asyncio.gather(*(_one(i) for i in items), return_exceptions=True)
```

Points obligatoires :

- **Session DB par tâche** : une `AsyncSession` n'est pas utilisable de façon
  concurrente. Toutes les boucles de la §2.1 partagent aujourd'hui une session
  unique avec commit par itération ; il faut leur passer `session_factory`
  (comme `map_work`) au lieu de `session`. Changements de signature :
  `review_decisions`, `_judge`, `_council`, `resolve_variants`,
  `_validate_type`, `judge_window`, `_fold`, `build_arc_summaries`,
  `run_contamination_probe`.
- **Idempotence préservée** (invariant 6) : chaque appel possède déjà sa clé
  (`idempotency_key` / `judge_key`) ; la parallélisation ne change pas les clés.
  Un arrêt/reprise ne re-joue que les appels non aboutis, quel que soit l'ordre.
- **Agrégation déterministe** : ne jamais agréger « à l'arrivée ». Cas concret
  de `resolve_variants` (`reduce.py:263-264`) : « la première candidate
  confirmée l'emporte » — en parallèle, conserver la priorité par **index de
  candidat** (ordre de fréquence), pas par ordre de retour. Idem
  `judge_window` : `aggregate_judge_results` doit recevoir les résultats dans
  l'ordre des passes, et `_judge` les verdicts dans l'ordre des lots.
- **Progression** : remplacer `enumerate(...)` par un compteur d'unités
  terminées (comme `done` dans `map_work`), les événements `{phase, current,
  total}` restant à l'échelle de la phase.
- **Échecs** : `return_exceptions=True` + consolidation comme `map_work:263-282`
  (un item en échec n'interrompt pas les autres ; l'erreur finale liste les
  items fautifs ; une annulation n'est jamais un échec d'item).

### 3.2 Par item

| # | Solution | Gain attendu | Priorité |
|---|---|---|---|
| 1 | `_judge` : `gather` sur les 5 lots (session par lot) | pré-passe : 5 × latence → ≈ 1 × latence | **P1** (constat utilisateur) |
| 2 | council : `gather` sur les désaccords | idem, jusqu'à N appels | **P1** (constat utilisateur) |
| 7 | `judge_window` : `gather` sur les passes | fenêtre de traduction : ÷3 (défaut) à ÷10 (renforcé) sur la phase de QA — le juge est le poste LLM le plus coûteux du pipeline de traduction | **P1** |
| 5 | `resolve_variants` : `gather` par paire (agrégation par index) | réduction : ÷jusqu'à 100 | P2 |
| 6 | `_validate_type` : `gather` par groupe ambigu | réduction : ÷groupes conflictuels | P2 |
| 3 | `build_arc_summaries` : `gather` par arc | résumés : ÷nombre d'arcs | P2 |
| 4 | `_fold` : `gather` des chunks **d'un même niveau**, barrière entre niveaux | résumés : ÷chunks par niveau | P2 |
| 9 | `run_translation` (chemin non-Temporal) : paralléliser **par arc** (continuité inchangée à l'intérieur d'un arc), avec sessions par chapitre — alignement sur `BookWorkflow` | livres entiers via CLI/manager : ÷`arc_concurrency` | P3 |
| 10 | `retranslate_segments` : idem (paralléliser par groupes de chapitres non contigus) | réparation ciblée multi-chapitres | P3 |
| 8 | `run_contamination_probe` : `gather` par segment | banc d'évaluation | P4 |

### 3.3 Cadrage de `FACTORY_LLM_MAX_CONCURRENCY`

- Conserver la sémantique actuelle : **plafond global** de requêtes en vol,
  FIFO dans la passerelle, partagé par toutes les passerelles du worker
  (`docs/architecture.md` le décrit déjà ainsi).
- Ne **pas** s'en servir comme parallélisme de phase : introduire ou exposer un
  paramètre explicite par phase (aujourd'hui `concurrency` du map, défaut 4,
  `orchestration/stages.py:181`), typiquement réglé à
  `min(FACTORY_LLM_MAX_CONCURRENCY, valeur de phase)` — le plafond de la
  passerelle reste la borne finale, aucun réglage fin nécessaire.
- Uniformiser : rattacher le `concurrency=4` codé en dur de `run_prepass` à la
  config (ex. `settings.prepass_concurrency`) et documenter les deux variables
  côte à côte dans `.env.example`, pour éviter la confusion observée.

## 4. Correctifs appliqués

Pattern unique : `factory/llm/parallel.py` — `fan_out` (fan-out borné,
résultats **dans l'ordre des unités**), `unit_session` (session DB par unité ;
séquentiel sur la session partagée sans `session_factory`), `unit_limit`.
Toutes les boucles de la §2.1 passent par ce helper ; l'idempotence par clé est
inchangée (invariant 6) et les commits restent « au fil de l'eau ».

| # | Correctif | Fichier(s) |
|---|---|---|
| 1 | lots du juge en parallèle | `prepass/review.py` (`_judge`) |
| 2 | arbitrage des désaccords en parallèle | `prepass/review.py` (`review_decisions`) |
| 3 | pliages d'arcs en parallèle (+ budget de sessions arcs × lots) | `prepass/summaries.py` (`build_arc_summaries`) |
| 4 | lots d'un même niveau de pliage en parallèle (barrière entre niveaux) | `prepass/summaries.py` (`_fold`) |
| 5 | validations de variantes en parallèle — agrégation par rang de fréquence (la première candidate confirmée l'emporte) | `prepass/reduce.py` (`resolve_variants`) |
| 6 | validations de type en parallèle — résolution dans l'ordre des groupes | `prepass/reduce.py` (`resolve_entities`) |
| 7 | passes du juge MQM en parallèle (÷3 à ÷10 sur la QA de fenêtre) | `qa/judge.py` (`judge_window`) |
| 8 | sondes de contamination en parallèle | `evaluation/contamination.py` |
| 9 | arcs en parallèle dans `run_translation` (continuité inchangée par arc) + **stabilisation M4** : parcours séquentiel final de tous les chapitres dans l'ordre N-1 → N, reprise des périmés (`context_hash` ≠ traductions finales présentes) — point fixe déterministe, un re-run complet ne re-traduit plus rien (invariant 6) | `translation/pipeline.py` |
| 10 | `retranslate_segments` : vagues de chapitres non adjacents en parallèle (la continuité N-1 → N chaîne les chapitres cibles voisins) | `translation/pipeline.py` |

Transversal :

- **`FACTORY_LLM_PHASE_CONCURRENCY`** (défaut 4) : parallélisme de phase, exposé
  dans `Settings.llm_phase_concurrency`, `.env.example` et `docker-compose.yml`.
  `run_prepass(concurrency=None)` en hérite ; le `concurrency=4` codé en dur
  est rattaché à la config. Distinction explicite : `FACTORY_LLM_MAX_CONCURRENCY`
  **plafonne**, `FACTORY_LLM_PHASE_CONCURRENCY` **lance**.
- **Verrous SQLite / sessions** : deux problèmes révélés par les tests, corrigés :
  1. les workers de `judge_window` et `run_contamination_probe` ne commitaient
     pas leurs journaux `llm_calls` (annulés à la fermeture de la session dédiée) ;
  2. `_translate_chapter` gardait sa transaction d'écriture ouverte (de
     `_persist_segment_terms`) pendant les fan-out parallèles → **deadlock SQLite**
     (chaque passe du juge attendait le verrou tenu par la session qui
     l'attendait). Les commits sont désormais faits aux frontières d'étape
     (termes de segment, scène, traduction, réparation) — aucun verrou d'écriture
     n'est plus tenu pendant un appel LLM ni pendant un fan-out.
- `_translate_chapter` sursigne les traductions d'un contexte précédent avant
  d'écrire les nouvelles (« une seule ligne finale par segment », invariant 9) —
  prérequis de la stabilisation (avant, une re-traduction laissait deux lignes
  finales).
- **Pool de connexions DB** : les fan-out ouvrent une session par unité — pointe
  ≈ `arc_concurrency × (1 + llm_phase_concurrency)` côté traduction,
  ≈ `llm_phase_concurrency + arcs_actifs` côté résumés. `db.engine.make_engine`
  dimensionne le pool en conséquence (10 + 20 de marge) et la formule est
  documentée dans `config.py` / `.env.example`.

### 4.1 Revue du commit — constats traités

Revue du commit de parallélisation (`4aef260`), 5 constats corrigés :

1. **`docker-compose.yml` : conversion CRLF involontaire** (tout le fichier
   réécrit pour 3 ajouts réels) — fins de ligne LF restaurées (contenu strictement
   identique, vérifié avec `git diff --ignore-cr-at-eol`).
2. **Reprise multi-arcs** : le `context_hash` incluant la continuité verbatim
   (`assembler._context_hash`), la re-traduction d'une couture rend périmés les
   chapitres suivants (cascade) et un re-run pouvait re-traduire indéfiniment
   selon l'entrelacement des arcs. La couture ciblée (`SEAM_CHAPTERS`) est
   remplacée par la **stabilisation** (item 9) : point fixe atteint en un run,
   re-run = zéro appel LLM. Couvert par
   `test_run_translation_multi_arc_reaches_fixed_point` (re-run avec transport
   qui lève `AssertionError` au moindre appel : preuve du point fixe).
3. **Budget de sessions DB** (voir ci-dessus) : pool dimensionné + formule
   documentée ; la docstring de `build_arc_summaries` ne surestime plus la
   borne.
4. **`translate_chapter`** : docstring « ne commit pas » devenue fausse par les
   commits aux frontières d'étape — reformulée.
5. **Phase `couture`** des événements de progression : documentée dans le
   `progress` de `run_translation` (`traduction` puis `couture`, œuvres
   multi-arcs uniquement).

Tests : `tests/unit/test_parallel.py` (ordre, borne, erreurs, annulation),
chemins parallèles couverts dans `test_judge.py`, `test_review.py`,
`test_reduce.py` (résultats identiques au mode séquentiel, sessions commitées),
reprise multi-arcs dans `test_translation_pipeline.py`.
Suite complète : 791 tests verts, `ruff check` et `mypy --strict` propres.

## 5. Remarques

- La parallélisation de la revue ne change pas le protocole M1 (collisions
  résolues, décisions justifiées) : les verdicts et les décisions du conseil
  sont indépendants les uns des autres ; seule la persistance
  (`persist_corrections`, append-only) reste séquentielle.
- Le chemin CLI/manager (`run_translation`) est aligné sur le chemin Temporal
  (`BookWorkflow`) sur le parallélisme des arcs, mais **plus strict** sur la
  reprise : la stabilisation M4 clôture chaque run sur un point fixe, alors que
  le chemin Temporal laisse la staleness résiduelle au mécanisme d'audit /
  d'invalidation (M4/M5) et peut re-traduire ses coutures à chaque re-run.
- Seul l'**ordre** des commits change pour les phases parallélisées : clés
  d'idempotence et contenus inchangés (temperature 0.0, prompts identiques) —
  reprise et reproductibilité conservées (invariant 6). Les œuvres multi-arcs
  dont les arcs se sont chevauchés voient leurs coutures re-traduites **une
  fois** (stabilisation), puis plus jamais.
