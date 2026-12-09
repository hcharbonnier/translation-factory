# Plan d'implémentation — translation-factory

Document d'implémentation v1.0 · 15 octobre 2026 · Statut : proposé
Référence : `docs/architecture.md` (v1.0). Ce document traduit l'architecture en plan de construction concret, module par module, avec les choix techniques SOTA et la cartographie sur les jalons M0–M6.

> **Note de mise à jour (25/10)** — plan d'origine. La couche LLM a été migrée
> depuis : client **SDK LiteLLM** (`factory/llm/client.py`) et configuration
> **en base** éditée uniquement par la webui (backends, modèles, rôles) ;
> `models.yaml`, son repli de démarrage, son import et le modèle de repli
> (`fallback`) sont **supprimés** (`docs/plan-migration-litellm.md`,
> D-M5/D-M17/D-M29). Les mentions de `models.yaml` / `gateway.py` ci-dessous
> décrivent le plan d'origine ; le reste de la structure est d'actualité.

## 0. Principes de construction

- **Un seul déploiement** : `docker-compose.yml` unique, CLI `translate-factory` comme point d'entrée.
- **Python 3.12**, gestion de paquets avec `uv` (lockfile `uv.lock`), code typé de bout en bout (mypy strict).
- **Pas de magie** : chaque étape déterministe est testable unitairement sans LLM ; chaque appel LLM passe par la passerelle et est journalisé.
- **Les invariants d'`AGENTS.md` l'emportent** : IDs stables, bible versionnée, contexte déterministe, invalidation par hash, typographie hors LLM.
- **Idempotence par construction** : toute activité est ré-exécutable sans effet de bord double (clé d'idempotence consultée avant tout appel LLM).

## 1. Structure du dépôt

```
translation-factory/
├── AGENTS.md
├── README.md
├── pyproject.toml            # dépendances, ruff, mypy, pytest
├── uv.lock
├── docker-compose.yml
├── .env.example
├── .gitignore
├── (historique : `models.yaml` supprimé — configuration LLM en base, D-M29)
├── docs/
│   ├── architecture.md
│   ├── implementation-plan.md
│   └── CHECKLIST.md
├── prompts/                  # prompts versionnés (un sous-dossier par version)
│   └── v5/                   # version active (v1-v4 figées)
│       ├── extract.json      # JSON schema de l'extraction (pré-passe)
│       ├── extract.md
│       ├── scene.md
│       ├── translate.md
│       ├── translate-constraints.md
│       ├── judge.md
│       ├── judge_confirm.md
│       ├── repair.md
│       ├── namer.md
│       ├── style_audit.md
│       ├── synonyms.md
│       ├── ui_locales.md
│       └── chapter_rule.md
├── src/factory/
│   ├── cli.py                # translate-factory ingest|prepass|translate|audit|export|status|cost
│   ├── config.py             # pydantic-settings, .env
│   ├── languages.py          # profils de langue (ingestion, QA, export)
│   ├── models/               # Pydantic v2 : IR, bible, QA, sorties LLM
│   │   ├── ir.py
│   │   ├── bible.py
│   │   └── qa.py
│   ├── db/
│   │   ├── engine.py         # async engine (psycopg)
│   │   ├── orm.py            # SQLAlchemy 2.0 ORM
│   │   └── migrations/       # Alembic
│   ├── ingestion/
│   │   ├── parser.py         # TXT / EPUB
│   │   ├── cleaner.py        # pubs, filigranes, notes d'auteur
│   │   ├── normalizer.py     # Unicode, OpenCC, ponctuation pleine largeur
│   │   ├── segmenter.py      # construction de l'IR, IDs stables
│   │   ├── arcs.py           # découpage en arcs
│   │   └── report.py         # rapport d'anomalies (arrêt si trou)
│   ├── prepass/
│   │   ├── map.py            # extraction structurée par chapitre (Batch)
│   │   ├── reduce.py         # résolution d'entités, fréquences, 1re apparition
│   │   ├── nomenclature.py   # règles de nomenclature (pinyin, sémantique…)
│   │   ├── style_guide.py    # guide de style versionné
│   │   └── review.py         # contrôle croisé (2e famille) + conseil
│   ├── context/
│   │   ├── assembler.py      # assemblage déterministe du prompt
│   │   ├── alias_index.py    # Aho-Corasick sur la table d'alias
│   │   └── continuity.py     # résumés hiérarchiques + verbatim
│   ├── translation/
│   │   ├── scene.py          # analyse de scène
│   │   ├── translator.py     # passe forte, sortie JSON [{id, fr}]
│   │   └── repair.py         # réparation ciblée (max 2 tentatives)
│   ├── qa/
│   │   ├── deterministic.py  # contrôles déterministes
│   │   ├── judge.py          # juge LLM, grille MQM
│   │   └── routing.py        # accepted / flagged / repair
│   ├── audit/
│   │   ├── arc_audit.py      # cohérence par arc
│   │   └── invalidation.py   # recalcul context_hash, marquage stale
│   ├── export/
│   │   ├── typography.py     # typographie par profil de langue cible (fr = référence)
│   │   └── epub.py           # reconstruction EPUB + JSONL bilingue
│   ├── llm/
│   │   ├── client.py         # enveloppe SDK LiteLLM (acompletion / aresponses), écrit llm_calls
│   │   ├── roles.py          # résolution des rôles (configuration en base)
│   │   ├── adapter.py        # cache, raisonnement, Batch (drapeau)
│   │   └── budget.py         # plafond de budget, pause/arrêt
│   ├── orchestration/        # jobs, étapes, pont Temporal
│   ├── temporal/
│   │   ├── app.py            # worker + enregistrement des workflows
│   │   ├── book_workflow.py
│   │   ├── arc_workflow.py
│   │   ├── chapter_workflow.py
│   │   └── activities/
│   │       ├── translation.py
│   │       ├── audit.py
│   │       └── export.py
│   ├── web/                  # FastAPI : auth, routers, schemas
│   ├── evaluation/           # calibration, bancs, sondes, annotation
│   └── locales/              # bundles d'interface (i18n)
└── tests/
    ├── unit/                 # typographie, segmentation, invalidation, Aho-Corasick
    ├── integration/          # ingestion -> export sur corpus miniature
    ├── web/                  # contrats API et statique
    ├── orchestration/        # jobs, reprises, workflows
    ├── qa/                   # contrats multilingues QA
    └── eval/                 # bancs et calibration
```

## 2. Stack technique (versions cibles)

| Besoin | Choix | Note |
|---|---|---|
| Langage | Python 3.12 | `uv` pour l'environnement et le lockfile |
| Orchestration | Temporal (Python SDK) | workers Python, `continue-as-new` |
| Passerelle LLM | SDK LiteLLM (`factory/llm/client.py`) vers une API **distante** | Aucun hébergement LLM dans le projet ; conf **en base**, éditée par la webui (D-M29) |
| BDD | PostgreSQL 16 (pgvector optionnel, non provisionné dans l'image par défaut) | deux bases : `temporal` et `factory` |
| ORM / migrations | SQLAlchemy 2.0 (async) + Alembic | `psycopg` comme driver |
| Validation | Pydantic v2 | schémas JSON des sorties LLM |
| Matching d'alias | `pyahocorasick` | Aho-Corasick, pas de vecteur |
| Conversion | OpenCC (traditionnel→simplifié) | via binaire ou `opencc-python-reimplemented` |
| EPUB | `ebooklib` | reconstruction depuis l'IR |
| Typage / lint | mypy strict, ruff | CI locale |
| Tests | pytest + pytest-asyncio | unit / integration / web / orchestration / qa / eval |
| Observabilité | table `llm_calls` + Temporal UI | Grafana en phase 2 |

## 3. Modèle de données (DDL de référence)

Implémenté via Alembic, une migration par jalon. Tables (voir `architecture.md` §5) :

- `works`, `arcs`, `chapters`, `segments` — IR, `source_hash`, `char_count`, `type`, statut d'ingestion.
- `entities` — `id`, `type`, `canonical_form`, `first_chapter`, `revealed_at_chapter`.
- `aliases` — `entity_id`, `alias_form`, `from_chapter`/`to_chapter`, `frequency`.
- `term_decisions` — `entity_id`, `target_form`, `strategie`, `justification`, `valid_from_chapter`, `valid_to_chapter`, `version`, `auteur`.
- `character_facts`, `address_matrix`, `style_guide`, `summaries` — versionnés, jamais modifiés en place.
- `segment_terms` — dépendance segment ↔ entité/décision (alimente l'invalidation).
- `translations` — `segment_id`, `attempt`, `texte`, `context_hash`, `idempotency_key`, `status`.
- `qa_results` — contrôles, scores MQM, verdict, juge.
- `llm_calls` — rôle, modèle, `prompt_version`, tokens, latence, coût, `idempotency_key`, payload archivé.
- `runs` — manifeste (modèles, prompts, bible, config, commit Git).

**Contraintes clés** : `translations.idempotency_key` UNIQUE ; index sur `segment_terms(entity_id)` ; `term_decisions` et `style_guide` en append-only (nouvelle version = nouvelle ligne).

## 4. Passerelle LLM

- `llm/client.py` enveloppe le **SDK LiteLLM** (`acompletion` / `aresponses`) ; aucun appel fournisseur spécifique dans le code métier.
- La configuration (backends, modèles, rôles `extractor`, `analyst`, `translator`, `judge`, `council`...) vit **en base**, éditée par la webui (écran « Modèles ») ; il n'existe plus de `models.yaml` ni de repli `fallback` (D-M29).
- `llm/adapter.py` encapsule les différences (prompt caching, raisonnement, graine) derrière une interface unique, couverte par `tests/unit/` (adapter, client, factory).
- Robustesse : retries **applicatifs** (D-M25 revise ; SDK emis avec `num_retries=0`, chaque tentative gatee) ; detection des reponses vides / tronquees / non conformes au schema -> nouvelle tentative bornee, puis flag (pas de repli de role).
- `llm/budget.py` : plafond de dollars par run ; signal Temporal `pause` à 90 %, `stop` à 100 %.

## 5. Workflows Temporal

- **BookWorkflow** : séquence des arcs, `continue-as-new` à chaque arc pour borner l'historique (des milliers de chapitres). Manipule des IDs uniquement.
- **ArcWorkflow** : enfant, exécuté en parallèle (concurrency `N` configurable). À l'intérieur, les chapitres sont séquentiels (continuité).
- **ChapterWorkflow** : enfant de l'arc, une scène à la fois ; assemble le contexte, traduit, QA, réparation.
- **Activités** : sans état, idempotentes, timeout + retry avec backoff. Chaque activité calcule sa clé d'idempotence et consulte `llm_calls` / `translations` avant tout appel LLM.
- **Couture** : après un arc, une activité de couture retraduit les 2–3 premiers chapitres de l'arc suivant avec les vraies dernières lignes traduites de l'arc précédent.

## 6. Détail par phase

### 6.1 Ingestion (M0)
1. `parser.py` : TXT (cas courant) et EPUB → texte brut + balisage.
2. `normalizer.py` : Unicode NFC, OpenCC si traditionnel, ponctuation pleine largeur.
3. `cleaner.py` : pubs, filigranes, liens, demandes de votes, notes d'auteur (→ `author_notes`, non traduites).
4. `segmenter.py` : hiérarchie œuvre→arc→chapitre→segment, ID `w{œuvre}.c{chapitre}.p{index}`, `source_hash`, `type`, jetons inline `<i>/<b>/<br/>` avec vérification d'équilibre.
5. `arcs.py` : découpage 50–100 chapitres (frontières naturelles d'abord, sinon taille fixe).
6. `report.py` : anomalies (doublons, trous, tronqué, fusionné) → rapport ; **le pipeline s'arrête sur un trou**.

### 6.2 Pré-passe (M1)
1. `map.py` : par chapitre, extraction structurée (JSON schema `prompts/v5/extract.json`) : entités, alias, relations, faits, registre, résumé 5–10 lignes. Indépendant → parallélisé, éligible Batch. Chaque phase parallélise ses unités indépendantes via `fan_out` (`llm_phase_concurrency`, défaut 4, 0 = illimité) ; la borne réelle reste `llm_max_concurrency` et le débit.
2. `reduce.py` : résolution d'entités (règles puis validation LLM des regroupements ambigus), fréquences, 1re apparition.
3. `nomenclature.py` : décisions par ordre décroissant de fréquence, règles par défaut (pinyin sans ton, nom de famille d'abord ; lieux pinyin + générique traduit ; sectes/techniques sémantique stable ; appellations via `address_matrix` ; tu/vous par couple + plage ; chengyu sans glose).
4. `style_guide.py` : voix, temps, registre par type de scène, chengyu, poésie, onomatopées, messages système.
5. `review.py` : 2e famille relit les 200 décisions les plus fréquentes + collisions ; désaccords → appel `council`.
6. Gel de la bible v0 (version + manifeste).

### 6.3 Contexte + traduction (M2)
1. `alias_index.py` : Aho-Corasick sur `aliases` ; détection exacte des alias dans la fenêtre.
2. `assembler.py` : préfixe stable (consignes + guide + résumé de l'œuvre + noyau bible) → bloc d'arc → entités présentes (décisions + fiches à date + `address_matrix`) → continuité (résumé chap. précédent + dernières lignes traduites) → fenêtre source avec IDs. `context_hash` sur les blocs 1–5 (refs/versions des résumés d'arc et d'œuvre compris) + version de prompt + config de rôle.
3. `scene.py` : analyse de scène (locuteurs, registre, implicites, références, passages à risque) ; injectée dans le prompt de traduction.
4. `translator.py` : rôle `translator`, raisonnement, sortie `[{id, fr}]`, température basse, guillemets droits neutres, interdits explicites.

### 6.4 QA (M2)
1. `deterministic.py` : alignement, équilibre balisage, CJK résiduel, ratio fr/zh par type, nombres/unités, noms vs bible, boucles/troncatures, ponctuation dialogues, tu/vous vs `address_matrix`.
2. `judge.py` : rôle `judge` (famille ≠ traducteur), grille MQM localisée par ID + sévérité, score de confiance.
3. `routing.py` : échec déterministe ou erreur majeure/critique → `repair.py` (max 2) ; score faible persistant → `flagged` + score ; sinon `accepted`.

### 6.5 Audit + invalidation (M4)
1. `arc_audit.py` : variantes d'un même terme, noms divergents, tu/vous incohérents, nouvelles entités sans décision, dérive de style sur échantillons.
2. `invalidation.py` : à chaque nouvelle version de décision → `segment_terms` → recalcul `context_hash` → `stale` si changé → file de re-traduction priorisée.

### 6.6 Export (M5)
1. `typography.py` : dispatch par profil de langue cible (profil `fr` = référence, autres = identité) ; profil `fr` : guillemets « » (espaces insécables intérieures), imbriqués “ ”, conversion des citations chinoises, espace insécable avant `:`, fine insécable avant `; ! ? »`, suspensions/tirets/apostrophes, nombres/ordinaux, casse des titres. Suite de tests unitaires complète (idempotence incluse).
2. `epub.py` : reconstruction EPUB (métadonnées, TOC, balisage préservé, glossaire optionnel) + JSONL bilingue d'alignement.

### 6.7 Pilote d'extension de paire (hors jalons, avant toute nouvelle paire)
Pour chaque nouvelle paire de langues, un pilote sur une œuvre peu diffusée (piège de contamination, cf. `architecture.md` §18) avant toute mise à l'échelle. En particulier pour ja→fr (profil `ja` implémenté : détection kana, chapitres `第N話`, nomenclature Hepburn) :
1. Calibration des bornes `RATIO_BOUNDS` du QA déterministe sur les mesures réelles de la paire (le repli `(0.5, 3.0)` n'est pas calibré hors zh→fr).
2. Re-pilote de coût (risque R8) : l'extrapolation du pilote M2 est calibrée zh→fr ; le ratio tokens source/cible varie fortement selon la paire — extrapoler à partir des appels journalisés dans `llm_calls`.
3. Revue des lectures Hepburn des noms propres (romanisation automatique, lectures arbitraires) sur l'échantillon du pilote.

## 7. Stratégie de tests

- **Unit** (sans LLM) : typographie (par profil de langue cible), segmentation et IDs, Aho-Corasick, invalidation par hash, contrôles déterministes, nomenclature.
- **Contract** : jeu de contrats de la passerelle (schéma strict, cache, raisonnement, Batch) — permet de changer de fournisseur sans casser le code métier.
- **Integration** : pipeline ingestion→export sur un corpus miniature (quelques chapitres) avec un LLM stub.
- **Banc d'essai interne** : 10–20 extraits stratifiés pour comparer versions de prompts/modèles pendant le développement.

## 8. Observabilité

- Chaque appel → `llm_calls` (rôle, modèle, `prompt_version`, tokens entrée/sortie/cachés/raisonnement, latence, coût, `idempotency_key`, payload archivé).
- Requetes SQL de coût d'abord (par phase/arc/chapitre, taux de réparation, taux de flagged, taux de cache, latence) ; Grafana en phase 2.
- Manifeste de run dans `runs` (modèles, prompts, bible, config, commit Git) → reproductibilité et ablations.

## 9. Déploiement

- `docker-compose.yml` : `temporal`, `temporal-ui`, `postgres` (bases `temporal` + `factory`), `worker` (concurrence réglable), `cli`, `web`. Optionnel : `grafana`. Aucun composant LLM : la connexion aux API de modèles se configure dans la webui (backends en base, D-M29) ; `.env` ne porte que l'amorçage (base et clé de chiffrement).
- Images épinglées par digest ; `uv.lock` ; version de Temporal figées pendant un run.
- Volumes `pgdata`, `artifacts` (content-addressed SHA-256). `pg_dump` planifié + test de restauration avant le pilote.
- `.env` pour l'amorçage (URL de base, clé de chiffrement) ; secrets hors dépôt.

## 10. Cartographie des jalons

| Jalon | Livrables | Critère de sortie |
|---|---|---|
| M0 | Schéma Postgres, ingestion, IR, rapport d'anomalies | 3 œuvres ingérées sans perte, tests d'alignement verts |
| M1 | Pré-passe 20 chapitres, bible v0, revue croisée | Collisions résolues, décisions justifiées |
| M2 | Traduction, QA déterministe, juge, réparation (100 chap.) | Banc d'essai passé, coût et durée extrapolés |
| M3 | Temporal complet, idempotence, reprise, budget | Test de coupure en plein run sans doublon |
| M4 | Parallélisme par arc, couture, audit, invalidation | Run complet sur une œuvre 1 000+ chapitres |
| M5 | Export EPUB, typographie, JSONL | EPUB valide, suite typographique verte |
| M6 | Protocole de comparaison humaine, échantillonnage | Jeu d'évaluation prêt |

Le détail opérationnel de chaque jalon, avec les cases à cocher, est dans `docs/CHECKLIST.md`.
