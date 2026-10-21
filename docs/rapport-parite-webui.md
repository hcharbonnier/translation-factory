# Rapport — parité webui / actions du pipeline

Document d'inventaire · 18 octobre 2026 · Statut : **W6 exécuté** (lots W6.1–W6.5 implémentés,
§8 ; reste volontairement hors UI : l'édition de conf) · Références : `docs/plan-webui.md`,
`docs/CHECKLIST.md`, `AGENTS.md`

## 1. Objet

Objectif : **toutes les actions du système doivent être pilotables depuis la webui**
(exemple nommé : l'import d'une œuvre). Ce rapport inventorie ce qui est couvert
aujourd'hui et ce qui manque, action par action, à partir de trois sources :

1. les commandes CLI (`src/factory/cli.py`) — surface métier de référence ;
2. les écrans du plan webui (§4) et l'API du contrat (§6) ;
3. les actions implicites des invariants (provenance, bible, invalidation, budget).

## 2. Synthèse

| Domaine | État | Écart principal |
|---|---|---|
| Import d'une œuvre (ingest) | **Couvert (W6.1)** | Upload multipart + rapport d'ingestion + écran Import |
| Édition de la bible | **Couvert (W6.2)** | Alias, faits, matrice d'appel, relations, guide de style éditables (régime versionné partagé) ; résumés en lecture (P3) |
| Cycle de vie d'une œuvre | **Couvert (W6.4)** | `DELETE /api/works/{id}` : marquage `archived_at` + copie de la source dans `archive_dir`, refus si job actif |
| Pilotage du pipeline (jobs) | Couvert | Options avancées exposées (W6.4) : `concurrency`/`chapters`, `force`/`only_chapters`, `glossary`/`output_dir` |
| Relecture des traductions | Couvert | — |
| Audit / invalidation | Couvert | — |
| Export | Couvert | Options `glossary`/`output_dir` exposées (W6.4) |
| Évaluation (bench, calibration) | **Couvert (W6.3)** | Job `bench` + écran Résultats ; calibration depuis jeu annoté uploadé |
| Provenance (runs, appels LLM, brouillons) | **Couvert (W6.3)** | `GET /api/llm-calls/detail`, `/llm-calls/{id}/payload`, `/works/{id}/runs` + écran |
| Comptes, rôles, journal d'audit | Couvert | Sessions personnelles listées et révocables (W6.5) |
| Configuration LLM | **Partiel** | Consultation + test ; modification volontairement hors UI (conf de déploiement) |
| Budget / plafond de coût | **Couvert (W6.4)** | `GET /api/budget` + commandes `pause`/`resume`/`stop` (opérateur, journalisées), badges UI |
| Infra (worker Temporal, proxy, TLS) | Hors périmètre | `GET /api/system/health` (DB, Temporal, endpoint LLM) ; monitoring worker : déploiement |

## 3. Parité CLI ↔ webui

| Commande CLI | Webui | Manque |
|---|---|---|
| `ingest(path, work_id, source_lang, target_lang)` | — | **Import d'œuvre** (§4.1) |
| `status()` | ✓ Tableau de bord (œuvres, chapitres, segments, bible) | — |
| `cost()` | ✓ Audit → Coûts LLM (`GET /api/llm-calls`) | détail par appel (§4.5) |
| `prepass(work_id, concurrency, chapters)` | ✓ job `prepass` (timeline) | `concurrency`/`chapters` (pilote) non exposés (§4.4) |
| `translate(work_id, temporal)` | ✓ job `translate` + bascule Temporal | — |
| `bench(work_id, sample_size, witness, probe_size)` | — | **Banc d'essai** (§4.2) |
| `audit(work_id, invalidate)` | ✓ Audit + `POST /api/works/{id}/invalidate` | — |
| `export(work_id, output, no_glossary)` | ✓ job `export` + téléchargements | `glossary`/`output_dir` non exposés (§4.4) |
| `calibrate(annotations)` | — | **Calibration du juge** (§4.2) |
| `worker()` | — (infra) | monitoring optionnel (§4.7) |
| `web`, `web_user` | ✓ CRUD comptes admin | — |

## 4. Détail des manques

### 4.1 Import d'une œuvre — P1 (exemple nommé)

Aujourd'hui : `POST /api/works/{id}/jobs` exige une œuvre **existante** ; le stage
`ingest` du registre (`factory/orchestration/stages.py`) existe mais n'est
déclenchable que depuis la CLI, qui crée l'œuvre. Les formats TXT **et EPUB** sont
déjà supportés (`parse_text`, `parse_epub`).

Proposition :
- `POST /api/works/ingest` — upload multipart (fichier), `source_lang`, `target_lang`,
  `work_id` optionnel ; bornes de taille (limite actuelle 64 KiB à relever pour un
  roman : ~10–50 Mo) et contrôle du type MIME ;
- réutilisation de `run_ingest_stage` (job `ingest` ou exécution directe + rapport) ;
  *(réalisé le 19/10 en asynchrone : 202 + job `ingest`, progression `jobs.progress`,
  rapport dans `jobs.result`)* ;
- `GET /api/works/{id}/ingestion-report` — rapport d'ingestion (`IngestionReport`) ;
- écran **Import** : dépôt de fichier, choix des langues, rapport d'ingestion affiché,
  lien vers la fiche œuvre créée.

### 4.2 Évaluation — P1

- `bench` (`evaluation/bench.py`, `run_bench`) : échantillon stratifié + sondes +
  extrapolation — entièrement hors UI. Proposition : job `bench` (params
  `sample_size`, `is_witness`, `probe_size`) + écran Résultats (BenchResult,
  ContaminationReport).
- `calibrate` (`evaluation/calibration.py`) : accord juge/humain + seuil suggéré —
  proposition : écran de calibration (upload d'annotations, seuil, courbes).

### 4.3 Édition complète de la bible — P1

Couvert : décisions de terminologie (`PATCH .../bible/entities/{eid}`), aperçu
d'impact, invalidation, historique/diffs, assistant synonymes.

Lecture seule (affiché, non éditable) : **alias** (+ bornes de chapitres),
**faits personnages**, **matrice d'appel** (tu/vous), **relations**, **guide de
style**, **résumés** (chapitre/arc/œuvre). Le plan §4.4 prévoyait ces familles dans
l'éditeur ; invariant 2/6 impose le même régime versionné (`auteur="human"`,
append-only + invalidation) pour toute édition.

Proposition : endpoints `PATCH /api/works/{id}/bible/{famille}/{ref}` (alias, facts,
address-rules, relations, style) partageant `factory/bible/edit.py` (verrou
optimiste, nouvelle version, `invalidate_stale`) ; écrans dédiés dans l'éditeur de
bible.

### 4.4 Paramètres de stages dans l'UI — P2

Les stages acceptent déjà des paramètres que l'UI n'expose pas : `concurrency` et
`chapters` (pré-passe pilote), `force`/`only_chapters` (traduction), `glossary`/
`output_dir` (export). Proposition : formulaire « options avancées » sur la timeline
et l'écran export (valeurs par défaut inchangées).

### 4.5 Provenance consultable — P2

Invariant 9 : tout est déjà journalisé (`runs`, `llm_calls`, payloads content-addressés
`factory/llm/artifacts.py`). L'UI ne montre que les **coûts agrégés**.

Proposition :
- `GET /api/llm-calls/detail` — journal paginé (rôle, modèle, tokens, coût, latence,
  version de prompt/bible, clé d'idempotence) avec filtres ;
- `GET /api/llm-calls/{id}/payload` — brouillon intermédiaire (artefact décodé) ;
- `GET /api/works/{id}/runs` — manifeste de run (modèles, prompts, bible, config,
  commit Git).

### 4.6 Budget et plafond de coût — P2

`FACTORY_BUDGET_USD`, pause auto à 90 % / arrêt à 100 % (`llm/budget.py`, signaux
Temporal) : ni affiché ni pilotable. Proposition : badge « budget consommé » sur le
tableau de bord et la fiche œuvre, `GET /api/budget` (plafond, consommé, statut) et
commandes `pause`/`stop` de budget (rôle éditeur+).

### 4.7 Cycle de vie d'une œuvre et infra — P2/P3

- **Suppression/archivage d'œuvre** (P2) : `archive_path` est déclaré dans la conf et
  jamais utilisé. Proposition : `DELETE /api/works/{id}` (archivage des artefacts +
  marquage, refus si job actif) + confirmation affichant les conséquences.
- **Monitoring worker Temporal** (P3) : santé du worker/task queue (simple `GET
  /api/system/health` : DB, Temporal, endpoint LLM).
- **Sessions personnelles** (P3) : `GET /api/auth/sessions` + révocation de ses
  propres sessions (aujourd'hui : admin uniquement via `/api/users/{id}`).
- **Conf modifiable depuis l'UI** (P3) : budget, concurrence, batch, `models.yaml` —
  aujourd'hui assumé hors UI (config de déploiement versionnée) ; à ne faire que
  derrière une validation stricte + journal d'audit, en gardant `.env`/`models.yaml`
  comme source de vérité.

## 5. Couvert aujourd'hui (rappel)

- **Auth/comptes** : login/logout/me/password (rotation des sessions), CRUD comptes,
  rôles `admin`/`editor`/`reader`, révocation de sessions, `audit_log` (admin),
  seed `admin`/`admin` + `translate-factory web-user`.
- **Pipeline** : `GET /api/works[/{id}]`, jobs (`POST .../jobs`, `pause/resume/stop/rerun`),
  SSE `GET /api/works/{id}/events`, timeline des étapes avec avertissement des
  conséquences de relance.
- **Bible** : entités (filtre type/fréquence/1re apparition), décisions versionnées
  (`human`, append-only, verrou optimiste), aperçu d'impact + invalidation,
  historique/diffs, assistant synonymes (rôle `analyst`, appel tracé).
- **Relecture** : vue bilingue + QA (déterministe + juge), édition humaine
  (`attempt+1`, `model="human"`), re-traduction ciblée segment/chapitre
  (`force` = nouvelles tentatives), marquage accepté/flaggué.
- **Audit/export** : signalements `arc_audit`, invalidation, export EPUB+JSONL
  (job idempotent), téléchargements confinés (`/api/artifacts/{id}`), coûts LLM.
- **Conf LLM** : `GET /api/llm/config` (clé masquée) + `POST /api/llm/test` par rôle.
- **Sécurité** : sessions révocables, CSRF lié à la session, CSP + en-têtes, bornes
  de corps, journal d'audit des mutations.

## 6. Hors périmètre assumé

- Hébergement LLM (endpoint **distant** via `.env` + `models.yaml`) — déjà retiré du
  compose (voir `docs/deployment.md`).
- TLS, rate limiting, compression : reverse proxy (`docs/deployment.md`).
- Worker Temporal : processus d'infrastructure, pas une action métier.

## 7. Phasage exécuté (W6)

1. [x] **W6.1 — Import d'œuvre** (§4.1) : upload + langues + rapport + écran.
2. [x] **W6.2 — Bible complète** (§4.3) : alias, faits, matrice d'appel, relations,
   guide de style (régime versionné + invalidation partagés).
3. [x] **W6.3 — Évaluation** (§4.2) + **provenance** (§4.5).
4. [x] **W6.4 — Budget, options de stages, archivage** (§4.4, §4.6, §4.7).
5. [x] **W6.5 — Système** : health, sessions personnelles (§4.7) — l'édition de conf
   reste volontairement hors UI (P3, `.env`/`models.yaml` source de vérité).
6. [x] **W7 — Aide contextuelle (utilisateur non technique)** : aucune action
   nouvelle ni retirée (§2 inchangé) ; l'UI devient utilisable sans culture
   technique — infobulles sur chaque champ/option/action, Guide & aide
   (`/guide`, glossaire + FAQ + recherche), mode « mots simples » (libellés
   seulement, fonctions et options avancées intactes), amorçage et colonne
   « Suite » (ce qu'il reste à faire), dialogues de confirmation qui listent les
   conséquences. Détail : `docs/plan-webui.md` §8 (W7), `docs/CHECKLIST.md` (M7).

Chaque lot garde les invariants 1–9 : IDs stables, versions append-only, appels LLM
tracés, invalidation par hash, journal d'audit des modifications humaines.

## 8. Réalisation (18/10)

- **W6.1** : `POST /api/works/ingest` (multipart, TXT/EPUB, 64 Mo, `work_id` optionnel
  validé) réutilise `ingestion.pipeline.ingest_file` (déterministe, sans LLM) ;
  `GET /api/works/{id}/ingestion-report` reconstruit le rapport depuis l'IR ;
  écran **Importer** (rapport détaillé + lien fiche œuvre). Dépôt du fichier sous
  `artifacts/uploads` (nom régénéré — aucun chemin client accepté).
- **W6.2** : migration `0010_bible_families.py` (`aliases.version/auteur`,
  `character_facts.auteur/supersedes_id`, `style_guide.auteur`, `works.archived_at`) ;
  `factory/bible/edit.py` étendu (alias, faits, matrice, relations, style — verrou
  optimiste sur la dernière version de la lignée, `invalidate_stale` partagé) ;
  endpoints `POST/PATCH .../bible/{aliases,facts,address-rules,relations}` + `PATCH
  .../bible/style` ; vue courante dédupliquée dans `db/persist.load_bible` (dernière
  version par forme/faits non remplacés) ; les alias `human` survivent à la
  re-dérivation du pré-passe ; l'assemblage ne montre qu'une règle par couple et par
  chapitre (la ligne `human` chevauchante prévaut). Éditeur de bible en onglets
  (Entités / Matrice d'appel / Relations / Guide de style) + panneaux alias et faits.
  Casse : forme d'alias et libellé de relation immuables sur révision (une évolution
  est un ajout daté, jamais une réécriture) — refus explicite 400.
- **W6.3** : stage `bench` au registre (params `sample_size`/`is_witness`/`probe_size`),
  `POST/GET /api/works/{id}/bench` (job + `BenchResult.as_dict` persisté) ; `POST
  /api/calibrate` (jeu annoté JSONL, `loads_annotations`, accord + seuil suggéré) ;
  écran **Évaluation**. Provenance : `GET /api/llm-calls/detail` (paginé, filtres),
  `GET /api/llm-calls/{id}/payload` (artefact décodé), `GET /api/works/{id}/runs` ;
  écran **Provenance**.
- **W6.4** : `GET /api/budget` + `POST /api/budget/{pause,resume,stop}` (état opérateur
  dérivé de `audit_log`, append-only — survit aux redémarrages ; état auto 90 %/100 %
  calculé sur la consommation) ; refus des étapes LLM (`prepass`/`translate`/`bench`)
  tant que le budget n'est pas `running` ; badges UI. Options de stages exposées
  (timeline « options avancées » + écran export) ; `output_dir` confiné au dépôt
  d'artefacts dans `run_export_stage`. `DELETE /api/works/{id}` : archivage (marquage
  `archived_at`, copie du fichier source dans `archive_dir`, refus si job actif,
  conséquences affichées avant confirmation).
- **W6.5** : `GET /api/system/health` (DB `SELECT 1`, pont Temporal, endpoint LLM +
  `models.yaml`) ; `GET/DELETE /api/auth/sessions` (ses propres sessions uniquement) ;
  écran **Système**.
- **Tests** : 34 tests ajoutés (`tests/web/test_ingest.py`, `test_bible_families.py`,
  `test_evaluation.py`, `test_provenance.py`, `test_budget_system.py`,
  `tests/unit/test_bible_families_persist.py`) — 628 tests verts, mypy strict et ruff
  clean, build front vert. Contrat §6 de `docs/plan-webui.md` mis à jour.
