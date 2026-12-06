# Plan d'implémentation — Web UI de pilotage et de retouche

Document de proposition · 18 octobre 2026 · Statut : **proposé**
Références : `AGENTS.md` (invariants), `docs/architecture.md`, `docs/implementation-plan.md`, `docs/CHECKLIST.md`.

## 0. Demande

Une web UI pour interagir avec la traduction **après chaque étape importante** :
piloter le pipeline (pause / reprise / relance d'une étape déjà faite), **retoucher la bible**
avec assistance LLM (propositions de synonymes), et gérer l'**authentification avec des
rôles différenciés** (compte par défaut `admin`/`admin`).

Contexte de déploiement : le front sera exposé **publiquement sur Internet** derrière un
reverse proxy qui prend en charge HTTPS, rate limiting et durcissement réseau. L'application
garde la charge de l'authentification, de l'autorisation, de la validation des entrées et de
la traçabilité des modifications.

## 1. Analyse de l'existant

### 1.1 Points d'appui (déjà en place, à réutiliser tels quels)

| Élément | Où | Usage par la UI |
|---|---|---|
| Pipeline par étapes (ingest → prepass → translate → audit → export) | `cli.py`, `ingestion/`, `prepass/`, `translation/`, `audit/`, `export/` | Chaque étape devient une action pilotable |
| Signaux `pause` / `resume` / `stop` + query `state` | `temporal/book_workflow.py` | Boutons pause/reprise/arrêt sur un run |
| Idempotence par `context_hash` + clé d'idempotence | `translation/pipeline.py`, `llm/client.py` | Relance sûre d'une étape, reprise sans doublon |
| Bible append-only (version + `auteur` déjà prévus : `human`) | `db/orm.py` (`term_decisions`, `style_guide`) | Retouche humaine = nouvelle version, jamais d'écrasement |
| Invalidation par hash (marquage `stale`, file de re-traduction) | `audit/invalidation.py` (`invalidate_stale`) | Déclenchée automatiquement après retouche de bible |
| Journal `llm_calls` (rôle, modèle, coût, latence, prompt) | `llm/client.py` | Toute suggestion LLM de l'UI passe par la passerelle → tracée |
| Tables `runs`, `chapters.status` | `db/orm.py` | Socle de l'état de pipeline exposé à l'UI |
| Passerelle LLM injectable (stub en test) | `tests/helpers.py` | Tests API sans réseau |

### 1.2 Ce qui n'existe pas

- Aucun serveur HTTP, aucune API, aucune UI (la mention « visionneuse en lecture seule, plus tard » d'`AGENTS.md` est remplacée par cette demande).
- Aucun modèle utilisateur / session / rôle.
- Aucun modèle d'**exécution d'étape** : aujourd'hui une commande CLI lance une étape et bloque ; il manque une table `jobs` (ou équivalent) pour suivre, pauser et relancer une étape depuis l'extérieur.
- Aucune édition humaine des traductions ni de la bible (le champ `auteur` existe mais n'est jamais posé à `human`).
- Le pré-passe n'est pas orchestré par Temporal (exécution directe en CLI) : la pause/reprise doit donc être portée par une couche d'orchestration commune, pas seulement par les signaux Temporal.

### 1.3 Contraintes d'invariant applicables (non négociables)

1. **Invariant 1** — l'API n'adresse que des IDs ; aucune clé de cache ou de routage calculée sur du texte brut.
2. **Invariant 2 / 6** — retoucher la bible crée une **nouvelle version** (append-only, `auteur="human"`) et **déclenche l'invalidation** (`invalidate_stale`) des segments dépendants ; la re-traduction est ensuite re-planifiable.
3. **Invariant 3** — l'assistant synonymes est un appel LLM **tracé** via la passerelle (rôle `analyst`/`council`), jamais un service externe muet.
4. **Invariant 5** — l'UI n'impose pas d'humain dans la boucle QA : elle **affiche** flags et scores, et permet des corrections volontaires ; le pipeline reste exécutable sans personne.
5. **Invariant 9** — toute modification humaine est traçable (utilisateur, horodatage, version, raison).

## 2. Décisions d'architecture

### D-W1 — Stack : API FastAPI + SPA React/TypeScript

- **Backend** : FastAPI (async, natif avec SQLAlchemy async + pydantic déjà en place, mypy strict, OpenAPI gratuit pour le contrat avec le front).
- **Frontend** : React + TypeScript + Vite, TanStack Query, composants Tailwind/shadcn. Justification : exposition publique + features avancées à terme (éditeur de bible avec diff de versions, vue bilingue côte à côte, tableaux filtrables, retours temps réel) — un rendu serveur simple plafonnerait vite.
- **Temps réel** : **SSE** (pas WebSocket) pour la progression des runs et des étapes — un flux serveur→client suffit, plus simple à opérer derrière un reverse proxy.
- Le front est livré comme assets statiques (build Vite) servis par le reverse proxy ou par FastAPI en dev.

### D-W2 — Authentification : sessions serveur en base + cookies httpOnly

- Table `users` + `sessions` (révocables), hash **argon2** (`argon2-cffi`).
- Cookie de session `HttpOnly`, `SameSite=Lax`, `Secure` (HTTPS délégué au proxy).
- **CSRF** : jeton double-submit exigé sur toute mutation (header `X-CSRF-Token`).
- Rôles : `admin` · `éditeur` · `lecteur` (voir §5).
- Seed au premier démarrage : `admin`/`admin` (exigence explicite) + avertissement de changement de mot de passe ; aucun autre compte par défaut.
- Ce qui reste délégué au reverse proxy : TLS/HTTPS, rate limiting, IP allow/deny, compression, cache. En revanche : validation stricte des entrées (pydantic), contrôle d'autorisation systématique par endpoint, journalisation des actions de modification, en-têtes de sécurité applicatifs (`X-Content-Type-Options`, `Referrer-Policy`).

### D-W3 — Couche d'orchestration des étapes (`factory/orchestration/`)

Modèle `Job` persisté : `id, work_id, stage, status (pending|running|paused|failed|done|canceled), params JSON, triggered_by, workflow_id, error, started_at, finished_at`.

- Deux exécuteurs derrière une même interface :
  - **Temporal** (traduction) : `start_workflow(BookWorkflow)` + signaux `pause`/`resume`/`stop` + query `state` — réutilise M3 tel quel ;
  - **exécuteur local asyncio** (ingest, prepass, audit, export) : entre deux unités de travail (chapitre / lot de chapitres), consultation d'un drapeau de pause persisté → pause coopérative, reprise exactement là où on s'est arrêté.
- La CLI existante continue de fonctionner (elle passe par la même couche, sans UI).
- États exposés à l'UI : `chapters.status` + `jobs` + `runs` agrégés par étape.

### D-W4 — API REST + SSE, contrat OpenAPI

Voir §6. Toute mutation est journalisée dans une table `audit_log` (utilisateur, action, entité, avant/après succinct).

### D-W5 — Santé des services : sondes réelles, jamais un faux `ok` (05/12/2026)

`GET /api/system/health` répond avec trois services (`db`, `temporal`, `llm`) et un
statut global `degraded` dès qu'un service n'est pas `ok`.

- **DB** : `SELECT 1` réel, pas un simple état de pool.
- **Temporal** : RPC de santé du `WorkflowService`, client éphémère et timeout court
  (`TEMPORAL_PROBE_TIMEOUT_S`, 3 s). `factory web` construit **toujours** le pont réel
  (`RealTemporalBridge`), donc un serveur absent affiche `down`, jamais un faux `ok`
  ni un `not_configured` trompeur.
- **LLM** : une sonde HTTP par **backend configuré** (pas par modèle), en parallèle,
  sans envoyer de secret. Toute réponse HTTP (y compris 401/403/404/405) prouve la
  joignabilité ; seuls DNS/TCP/TLS/timeout/transport valent `down`. Aucun backend
  configuré vaut `not_configured`, distinct de `down`. L'UI affiche le résultat par
  backend (statut HTTP, latence, détail court sans secret).
- L'endpoint est **borné** et ne sonde pas en arrière-plan : chaque appel fait ses
  sondes à la demande, sans polling ni état persistant.
- Le **mode durable** exige Temporal + worker + base partagée (voir
  `docker-compose.yml`) ; le mono-conteneur sans Temporal reste utilisable en local,
  mais la santé affiche honnêtement Temporal `down`.

## 3. Modèle de données (migration `0008_webui.py`)

> Numérotée `0008_webui.py` (et non `0005`) : les révisions `0005`–`0007` existaient déjà.
> Le modèle ajoute `users.must_change_password` (porteur de l'avertissement du seed
> `admin`/`admin`, § D-W2) ; les autres tables sont celles décrites ci-dessous.
> W2 : colonne `jobs.result` ajoutée (migration `0009_jobs_result.py`) — résumé
> d'exécution d'une étape, conservé au-delà des événements SSE éphémères (invariant 9).

```
users        id · username UNIQUE · password_hash · role · is_active · created_at · last_login_at
sessions     id · user_id · token_hash · csrf_hash · expires_at · created_at · ip · user_agent
jobs         id · work_id · stage · status · params JSON · triggered_by · workflow_id · error · started_at · finished_at
audit_log    id · user_id · action · entity_type · entity_id · detail JSON · created_at
```

Adaptations minimales sans casser l'existant :
- `translations` : usage du champ existant — édition humaine = nouvelle ligne `attempt = max+1`, `model="human"`, `status="accepted"` (provenance intacte, invariant 9) ;
- `term_decisions` / `style_guide` : édition humaine = nouvelle version, `auteur="human"` (le schéma le prévoit déjà) ;
- `chapters.status` : valeurs effectives documentées (`ingested → prepassed → translating → translated → audited → exported`, plus `stale` via l'invalidation).

> **Note (22/10)** : les maquettes d'écrans de cette section ont été supersédées
> par la refonte UI/UX livrée — voir `docs/rapport-ui.md` (design system, shell à
> rail latéral, vue pipeline unifiée). Les jalons W1–W8 restent la référence
> fonctionnelle.

## 4. Écrans

0. **Guide & aide** (`/guide`) — aide contextuelle : parcours « premiers pas », explication de
   chaque étape, glossaire des mots techniques, questions fréquentes. Recherche plein texte et
   lien profond (`#topic-<id>`) depuis les infobulles (voir §8, W7).
1. **Connexion** — formulaire login, gestion du changement de mot de passe.
2. **Tableau de bord** — œuvres, état d'avancement par étape, coût cumulé (`llm_calls`), budget consommé, jobs en cours/pausés/en échec.
3. **Fiche œuvre / pipeline** — timeline des étapes avec actions : lancer, **mettre en pause**, **reprendre**, arrêter, **relancer une étape déjà faite** (avec avertissement des conséquences d'invalidation). Progression en direct (SSE) par arc/chapitre.
4. **Éditeur de bible** (cœur de la demande) :
   - entités : liste filtrable (type, fréquence, 1re apparition), alias, faits personnages, matrice d'appel, guide de style ;
   - édition de la décision de terminologie : forme cible, stratégie, justification, bornes de validité (chapitres) ;
   - **assistant synonymes** : bouton « proposer des variantes » → appel LLM tracé (rôle `analyst`, famille ≠ traducteur pour la relecture) → liste de candidats avec justification → sélection → nouvelle version `auteur="human"` ; mode **multi-modèles** (une section par backend/modèle, coût/latence/cache, échec isolé par modèle), « Use » ne fait que préremplir la forme cible ;
   - **occurrences source** : panneau paginé par entité (chapitre/segment, extrait ancré sur la forme, chip de statut de traduction, états vide/erreur/tronqué) ;
   - **relecture de décision** : action éditeur « Re-evaluate this term » → aperçu `reviewer`/conseil **consultatif, sans écriture de décision** ;
   - **filtres** : « Undecided only » et « Undefined gender only », persistés dans l'URL (`?decision=&gender=`) ;
   - **aperçu d'impact** avant validation : nombre de segments/chapitres qui passeront `stale` ; bouton « valider et invalider » qui crée la version puis appelle `invalidate_stale` ;
   - historique des versions + diff (v_n → v_n+1).
   - **onglet « Data quality »** : audit lecture seule groupé par entité (alias inutilisé, occurrence hors plage d'alias, décision après premier usage, script cible étranger au profil, alias imbriqué, forme cible vide), compteurs, échantillons de chapitres bornés, note de troncature, liens vers l'éditeur ; **aucun auto-fix ni action d'écriture**.
5. **Relecture de traduction** — vue bilingue source/cible par chapitre et par segment, résultats QA déterministes + verdict du juge, édition manuelle d'un segment (nouvelle `attempt`), re-traduction ciblée d'un segment ou d'un chapitre, marquage accepté/flaggué.
6. **Audit** — signalements (variantes de terme, tu/vous, entités sans décision), actions de correction rapides (saut vers l'éditeur de bible), bouton d'invalidation.
7. **Export** — déclenchement EPUB + JSONL, téléchargement des artefacts.
8. **Administration** (admin) — CRUD utilisateurs, rôles, réactivation, révocation de sessions, journal d'audit.

## 5. Rôles et droits

| Action | lecteur | éditeur | admin |
|---|---|---|---|
| Consulter dashboards, bible, traductions, QA, exports | ✓ | ✓ | ✓ |
| Lancer / pause / reprise / relance d'étape | — | ✓ | ✓ |
| Retoucher bible (versions `human`, assistant synonymes) | — | ✓ | ✓ |
| Éditer / re-traduire un segment | — | ✓ | ✓ |
| Déclencher audit / invalidation / export | — | ✓ | ✓ |
| Gérer utilisateurs, rôles, sessions, journal d'audit | — | — | ✓ |

Séparation familiale de modèles préservée : les suggestions de synonymes utilisent le rôle
`analyst` (relecture/council), jamais `translator` (invariant 5 sur le juge ; même logique).

Les valeurs échangées par l'API sont les slugs ASCII `admin` / `editor` / `reader`
(les libellés du tableau ci-dessus).

## 6. API (extrait du contrat)

```
POST /api/auth/login · /logout · GET /api/auth/me · POST /api/auth/password
GET/POST/PATCH /api/users                          [admin]
GET  /api/auth/sessions · DELETE /api/auth/sessions/{id}   (sessions personnelles)
GET  /api/works · GET /api/works/{id}              (état agrégé par étape)
POST /api/works/ingest                             upload multipart (TXT/EPUB) → job `ingest` (202 + progression) [éditeur]
GET  /api/works/{id}/ingestion-report              rapport d'ingestion reconstruit
DELETE /api/works/{id}                             archivage (marquage + copie source) [éditeur]
DELETE /api/works/{id}/purge                       suppression définitive (œuvre archivée, purge complète en base) [éditeur]
POST /api/works/{id}/jobs                          {stage, params} → lance une étape
POST /api/jobs/{id}/pause | /resume | /stop | /rerun
GET  /api/works/{id}/events                        SSE : progression jobs/chapitres
GET  /api/works/{id}/bible                         (entités, familles, style, versions)
GET  /api/works/{id}/bible/entities/{eid}
PATCH /api/works/{id}/bible/entities/{eid}         nouvelle version + invalidation optionnelle
POST /api/works/{id}/bible/entities/{eid}/synonyms {contexte} → candidats LLM tracés
POST /api/works/{id}/bible/entities/{eid}/synonyms/multi {contexte, model_ids?} → propositions multi-modèles
GET  /api/works/{id}/bible/entities/{eid}/occurrences  occurrences source paginées (bornées)
POST /api/works/{id}/bible/entities/{eid}/review       aperçu de relecture (aucune écriture de décision)
GET  /api/works/{id}/bible/quality                     audit de qualité lecture seule, borné
POST/PATCH /api/works/{id}/bible/aliases[/{ref}]   famille alias (versionné, human) [éditeur]
POST/PATCH /api/works/{id}/bible/facts[/{ref}]     famille faits (supersede) [éditeur]
POST/PATCH /api/works/{id}/bible/address-rules[/{ref}]  matrice d'appel [éditeur]
POST/PATCH /api/works/{id}/bible/relations[/{ref}] famille relations [éditeur]
PATCH /api/works/{id}/bible/style                  guide de style (nouvelle version) [éditeur]
GET  /api/works/{id}/chapters/{n}/segments         (bilingue + QA)
PATCH /api/segments/{id}                           édition humaine (nouvelle attempt)
POST /api/segments/{id}/retranslate · /api/chapters/{n}/retranslate
GET  /api/works/{id}/audit · POST /api/works/{id}/invalidate
POST /api/works/{id}/export · GET /api/artifacts/{id}
POST /api/works/{id}/bench · GET /api/works/{id}/bench     banc d'essai (job + résultat)
POST /api/calibrate                                jeu annoté JSONL → accord + seuil [éditeur]
GET  /api/llm-calls                                coûts, par étape
GET  /api/llm-calls/detail                         journal paginé (filtres rôle/run/statut)
GET  /api/llm-calls/{id}/payload                   brouillon intermédiaire (artefact décodé)
GET  /api/works/{id}/runs                          manifestes de run (modèles, prompts, commit)
GET  /api/budget · POST /api/budget/{pause|resume|stop}   plafond/consommé + commandes [éditeur]
GET  /api/system/health                            DB (SELECT 1) · Temporal (RPC borné) · backends LLM (une sonde HTTP chacun)
```

Sémantique pause/arrêt/reprise/relance :
- **Pause** : signaux Temporal (traduction) ou drapeau persisté (autres étapes) consulté entre unités de travail ; aucune unité n'est coupée en plein milieu (l'idempotence couvre le cas d'un crash).
- **Arrêt** : arrêt **dur** — le travail en cours est interrompu. Exécuteur local : la tâche d'exécution est annulée, donc les requêtes LLM en vol sont abandonnées et aucune nouvelle n'est lancée. Mode durable : le workflow Temporal est annulé, ce qui annule les activités en cours (et leurs requêtes LLM). La tentative interrompue est journalisée (`llm_calls.status="canceled"`, invariant 9) ; l'unité de travail interrompue est reprise au rerun (idempotence). Un job lancé par un autre processus ne peut pas être annulé en dur : le drapeau persisté est alors pris en compte à l'unité suivante (arrêt coopératif).
- **Reprise** : reprise à l'unité suivante non finalisée — les clés d'idempotence garantissent zéro doublon.
- **Relance** : `rerun` sur une étape terminée. Conséquences affichées avant confirmation : relancer le pré-passe crée une nouvelle version de bible → invalidation en cascade ; relancer la traduction d'un chapitre ne traite que ce qui est `stale` ou forcé (`force=true` = nouvelles `attempt`).

## 7. Sécurité — répartition application / reverse proxy

| Couche | Application | Reverse proxy |
|---|---|---|
| HTTPS / TLS | en-têtes `Secure` sur cookies | ✓ |
| Rate limiting (login, API) | verrouillage léger de compte (optionnel) | ✓ |
| Authentification | ✓ (argon2, sessions révocables) | — |
| Autorisation (rôles) | ✓ (par endpoint, matrice §5) | — |
| CSRF | ✓ (double-submit) | — |
| Validation des entrées | ✓ (pydantic, tailles max upload) | — |
| Traçabilité | ✓ (`audit_log` + `llm_calls`) | logs d'accès |
| Secrets | `.env` hors dépôt (déjà en place) | — |

## 8. Phasage d'implémentation

### W1 — Socle API + authentification
- Migration `0008_webui.py`, modèles `users/sessions/audit_log`, seed `admin`/`admin`.
- App FastAPI (`src/factory/web/`), middleware session + CSRF + contrôle de rôle.
- Écran de connexion + shell de l'application (routing, garde de rôle).
- Tests : matrice de droits par endpoint, login/logout/révocation, CSRF.

### W2 — Pilotage du pipeline (pause / reprise / relance)
- Modèle `jobs` + couche `factory/orchestration/` (exécuteur local + exécuteur Temporal).
- Endpoints jobs + SSE de progression ; refonte légère de `cli.py` sur la même couche.
- Écrans : tableau de bord, fiche œuvre / timeline des étapes.
- Tests : pause/reprise d'un pré-passe simulé sans perte ni doublon ; relance d'étape ; crash recovery.

### W3 — Éditeur de bible + assistant synonymes
- Endpoints bible (lecture, édition versionnée `human`), `invalidate_stale` branché.
- Endpoint `/synonyms` : prompt dédié `prompts/v3/synonyms.md` (la version active des
  prompts est v3, et non v2 comme indiqué initialement), sortie structurée JSON,
  appel tracé (rôle `analyst`).
- Écrans : éditeur d'entités, aperçu d'impact, historique/diff de versions.
- Tests : édition → nouvelle version → marquage `stale` ; suggestions synonymes avec passerelle stub ; jamais d'écrasement d'une version.

### W4 — Relecture de traduction, audit, export
- Écrans : vue bilingue segment/chapitre, panneau QA, édition manuelle (nouvelle `attempt`), re-traduction ciblée, audit + actions, export/téléchargement.
- Tests : édition humaine = `attempt+1` ; re-traduction ciblée ; export idempotent.

### W5 — Durcissement et documentation
- Revue sécurité applicative (en-têtes, tailles, sessions, journal d'audit), seeds et migration de rôles.
- Mise à jour `AGENTS.md` (ligne UI du tableau de stack), `docs/CHECKLIST.md` (nouveau jalon **M7 — Web UI**), `docker-compose.yml` (service `web`), exemple de config reverse proxy (Caddy/nginx) en annexe.
- Tests end-to-end légers (parcours login → pause → retouche bible → reprise).

### W7 — Ergonomie et aide contextuelle (utilisateur non technique)

Objectif : rendre la webui utilisable **sans culture technique**, **sans retirer aucune
fonctionnalité**. L'aide est *additive* : rien n'est masqué, les options avancées et les
détails techniques restent accessibles en permanence.

Livrable front (aucun changement de contrat API) :

- **Socle d'aide** (`webui/src/help/`) :
  - `content.ts` — source unique de vérité : ~90 sujets (langage courant + complément technique
    + étapes + avertissement + sujets liés) et ~60 libellés d'interface ;
  - `index.tsx` — composants : `HelpTip` (bouton « ? » au survol/au clic, panneau flottant
    positionné en `fixed`, navigation clavier, `Échap` pour fermer), `HelpField` (libellé +
    infobulle + phrase d'explication), `HelpNote` (encadré d'explication), `Term` (mot technique
    cliquable), `ErrorNote` (erreur + conseil d'action), `useConfirm` / `usePrompt` (dialogues
    explicatifs qui remplacent `window.confirm` / `window.prompt`) ;
  - `SimpleModeProvider` + `useT()` — bascule **« Mots simples »** : elle ne change que la
    formulation des libellés (étapes, états, rôles, colonnes, boutons) et l'affichage des
    explications de ligne ; les options avancées, les identifiants, les données brutes et les
    journalisations restent accessibles dans les deux modes. Préférence mémorisée en
    `localStorage` (aucun effet serveur).
- **Écran « Guide & aide »** (`/guide`) : démarrage rapide (les six étapes), explication longue
  de chaque étape et de chaque écran, glossaire, questions fréquentes, recherche plein texte,
  lien profond depuis chaque infobulle (`/guide#topic-<id>`).
- **Amorçage** : carte « Bienvenue » (dismissible, `localStorage`) sur le tableau de bord et
  colonne « Suite » qui indique, pour chaque œuvre, **ce qu'il reste à faire** et pourquoi
  (`webui/src/pages/nextStep.ts`).
- **Annotations de tous les écrans** : chaque champ, option, bouton, colonne et message
  d'erreur porte une explication contextuelle ; les conséquences d'une action risquée
  (archivage, purge, invalidation, relance d'étape, suppression de compte) sont détaillées
  *avant* confirmation, avec la liste des effets.

Contraintes tenues : le contenu d'aide est une constante de compilation du front (invariant 1 :
aucune clé de cache ou de routage calculée sur du texte libre côté serveur) ; aucune action
existante n'est retirée ni désactivée ; le pipeline reste exécutable sans personne dans la
boucle (invariant 5).

### W8 — Interface localisable (anglais livré, autres langues générées à la demande)

Une langue d'interface = **un fichier JSON** (`locales/<code>.json`), traduisible
par le modèle configuré.

- **Format du bundle** (`webui/src/i18n/types.ts`, miroir TS de `factory/locales/bundle.py`) :
  `strings` (chaînes), `labels` (libellés simple/technique), `help` (sujets
  d'aide contextuelle). **Chaque chaîne porte son contexte d'usage (`context`) et
  le lien vers son aide contextuelle (`help`)** — c'est ce lien qui permet au
  modèle de comprendre dans quel cas un libellé est employé (511 chaînes sur 599
  sont liées à un sujet d'aide ; les autres portent au moins leur contexte).
- **Sources** : `locales/parts/<partie>.<langue>.json` (une partie par écran,
  reviewable), fusionnées par `npm run i18n:bundle` (`webui/scripts/merge-locales.mjs`)
  en `locales/en.json` (langue source, **seul bundle livré**). La fusion contrôle
  les liens d'aide et les doublons ; les autres langues sont générées à la demande.
- **Runtime front** (`webui/src/i18n/`) : `useI18n()` expose `t(key, params?)`,
  `label(key)` (simple/technique), `help(topic)`, `locale`/`setLocale`. Seul le
  bundle `en` est importé à la compilation (aucun appel réseau au démarrage) ;
  les traductions générées sont chargées depuis l'API. La langue
  par défaut est **l'anglais**, la préférence est mémorisée dans le navigateur.
- **Ajout d'une langue** (écran Système, rôle éditeur+) : `POST /api/locales`
  traduit le bundle source **par lots** via la passerelle (rôle `translator`,
  prompt `prompts/v3/ui_locales.md`), journalise chaque appel (`llm_calls` :
  rôle, modèle, version de prompt, coût, latence — invariant 9) et écrit
  `locales/<code>.json`. La traduction est asynchrone (plusieurs minutes) :
  l'avancement suit par `GET /api/locales/{code}/progress` ; une clé
  d'idempotence calculée sur la source + la cible + le lot fait que relancer
  reprend les appels déjà payés. `DELETE /api/locales/{code}` (administrateur)
  retire une langue générée ; la langue source est protégée.
- **Sécurité** : code de langue validé (pas de traversée de chemin), liste et
  lecture des bundles publiques (l'écran de connexion choisit sa langue avant
  toute authentification), écriture réservée aux éditeurs+.

### W10 — Plan de modèles guidé par slots (06/12/2026)

Ajout **additif** à l'espace admin « Modèles » : un onglet **« Plan de modèles »** est le
chemin normal de configuration des modèles par *slots de capacité* — aucun preset, aucune
dérivation depuis les rôles courants, un plan neuf est **vide**. L'**éditeur par rôle** n'est
plus un onglet principal : il s'ouvre depuis l'action **« Advanced settings »** du plan
(« Open the per-role editor ») comme **vue dédiée**, avec un retour « Back to the model plan »
vers le plan. Le plan ne remplace pas cet éditeur : il propage le couple backend/modèle et le
`thinking` tri-état du slot (`Inherit`/`On`/`Off`) aux rôles du slot.

| Slot | Rôles servis | Qualités attendues |
|---|---|---|
| `main` | `translator`, `extractor`, `summarizer`, `analyst`, `chapter_rule_generator`, `namer`, `reviewer`, `council` | qualité de traduction en langue cible, sortie structurée fiable, contexte long, coût/volume |
| `judge` | `judge` | famille différente du modèle principal, raisonnement et sortie structurée, calibrage MQM |
| `second_chance` (optionnel) | `second_chance_translator` | strictement plus fort que le modèle principal, autre modèle/famille ; repli sur le slot `main` s'il est vide |

Compromis assumé du mode équilibré : `main` sert aussi `namer`, `reviewer` et `council` avec
le **même** modèle, ce qui réduit l'indépendance attendue par D-J35 (nommage vs
relecture/conseil, anti-auto-préférence). L'UI émet un avertissement **non bloquant**
`main_shared_naming_review_independence` ; une surcharge de rôle (`Advanced settings`) rend
un modèle distinct et fait disparaître l'avertissement dès que moins de deux de ces rôles
sont encore servis par `main`.

- **Deux actions distinctes** : *Enregistrer* persiste le plan sans écrire aucun rôle
  (`PUT /api/llm/model-plan`, inerte, `config_version` inchangé) ; *Appliquer*
  (`POST /api/llm/model-plan/apply`) écrit les rôles de façon **atomique** après validation de
  la garde de raisonnement D-J35 et de l'échelle d'effort, ignore les rôles surchargés,
  conserve les autres paramètres du rôle et confirme le rayon d'invalidation avant écriture.
- **Thinking tri-état par slot** : chaque sélection porte `thinking` — `Inherit` (**défaut**,
  champ absent ou `null` : chaque rôle conserve son thinking stocké), `On` (force la pensée)
  ou `Off` (la coupe). Le tri-état est transporté tel quel dans le corps d'enregistrement
  (`PUT`) et dans l'**aperçu live** ; un changement de thinking **seul** déclenche l'aperçu.
  `Off` est une **borne dure** : l'application efface `reasoning_effort` et `reasoning_budget`
  du rôle dans la même écriture (l'échelle d'effort reste stockée mais **inerte**). Sur un
  profil `on_off`, `On` est **non borné** (avertissement `reasoning_toggle_unbounded`), tandis
  que `Off` est une borne dure : l'avertissement on/off est alors **masqué** pour ne pas
  contredire l'état. Changer de modèle conserve le tri-état explicite du slot. Un slot
  `second_chance` vide hérite du modèle **et** du `thinking` du slot `main` ; un
  `Inherit` hérité laisse chaque rôle garder son propre thinking stocké.
- **Persistance v3** : le plan reste une **seule valeur JSON** `app_settings.model_plan`,
  désormais en version **3** (structure équilibrée `main`/`judge`/`second_chance`). La
  lecture reste **tolérante aux anciens plans** : `main` est lu depuis l'ancien slot
  `translator` s'il est présent, `judge`/`second_chance` gardent leur identifiant, et les
  anciens slots `naming`/`utility` sont **ignorés** — les rôles concernés conservent leur
  modèle courant jusqu'à la prochaine application (aucune surcharge silencieuse). Aucune
  migration ni réécriture avant le prochain *Enregistrer* (qui réécrit en v3).
- **Aperçu live non persistant** : `POST /api/llm/model-plan/preview` accepte le **même corps**
  que le PUT (`slots`, `overrides`) et renvoie la **même** vue (slots, rôles projetés,
  avertissements) **sans écrire** `app_settings`, aucun rôle, ni `config_version` — et sans
  entrée d'audit. L'UI l'appelle **débouncée** (~400 ms) à chaque sélection/surcharge (y
  compris un changement de `thinking` seul) et ignore les réponses obsolètes (séquence de
  requête) : les conflits projetés et l'avertissement `toggle` apparaissent **avant** tout
  Enregistrer. *Enregistrer* reste inerte, *Appliquer* garde sa sémantique (pré-vol +
  confirmation) et utilise le **plan persisté** : le bouton est **désactivé tant que le plan
  local est modifié** (Save requis).
- **Vocabulaire de borne unique** : `reasoning_compatibility` expose `bound_kind` —
  `hard` (budget de tokens, borne graduée), `indicative` (effort, borne douce), `on_off`
  (bascule fiable : pensée ON non plafonnée), `none` (profil inconnu ou raisonnement imposé) —
  plus `can_disable` et `can_bound_reasoning` (vrai uniquement pour une borne **graduée**
  `hard`). Badges UI : « hard bound », « indicative bound », « on/off only », « incompatible » ;
  un modèle `toggle` n'est **jamais** dit « borné ». Le texte du plan devient
  « on/off only: thinking ON is unbounded; thinking OFF is a hard bound… ».
- **Règles avancées** : surcharge par rôle (le plan saute le rôle), conservée dans la section
  « Advanced settings » du plan, et **vue dédiée de l'éditeur par rôle** ouverte depuis cette
  section ; un bouton de retour ramène au plan. L'éditeur conserve **tous** ses réglages fins
  (modèle, thinking tri-état, effort, budget, max_token, température, échelle d'effort,
  output_mode, test, aperçu d'impact). Les sélections devenues indisponibles sont désactivées.
- **Avertissements** non bloquants (famille juge/`main`, seconde chance identique ou de même
  famille que `main`, raisonnement `toggle` on/off seulement, et **indépendance réduite** du
  nommage/relecture/conseil) ; bloquent l'application
  les erreurs `reasoning_incompatible` et `selection_unavailable`. `reasoning_incompatible`
  couvre les réglages **projetés** du rôle (profil publié incompatible — ex. `toggle` +
  `reasoning_effort` — et échelle d'effort refusée), exactement ceux que `role_impact` et
  `save_role` refusent : la vue, l'aperçu et l'application partagent la même validation. La
  famille est dérivée du préfixe fournisseur, jamais devinée. L'avertissement
  `reasoning_toggle_unbounded` est **masqué** quand le slot force `thinking: off` (borne dure).
- Contrat et tests dans `tests/unit/test_model_plan.py` (tri-état par défaut, projection
  Inherit/On/Off, borne Off), `tests/web/test_model_plan.py` (aperçu non persistant, conflits
  projetés, apply Off/On/Inherit, héritage seconde chance, plans v1/v2 tolérés, mapping
  `translator`→`main`, bump unique), et
  côté UI `webui/tests/model-plan.test.tsx` (2 slots + seconde chance, tri-état persisté,
  aperçu live dont thinking seul, badge `on/off only`, debounce/race) et
  `webui/tests/models-roles-advanced.test.tsx` (onglet « Rôles » retiré, vue dédiée depuis
  le plan, édition par rôle) ; survol du jalon dans `docs/CHECKLIST.md` §9.

### W11 — Bible : occurrences, relecture et qualité des données (06/12/2026)

Extension **additive** de l'éditeur de bible (W3), sans modifier les invariants d'écriture
(append-only, `auteur="human"`, invalidation par hash).

- **Synonymes multi-modèles** : l'assistant appelle
  `POST .../synonyms/multi` (`{context, model_ids?}`) et rend **une section par
  backend/modèle** avec candidats, justification, coût, latence, état du cache et erreur
  isolée par modèle. Par défaut, tous les modèles actifs sur un backend activé sont
  proposés ; une sélection explicite est validée (404 inconnu, 409 inactif/backend
  désactivé, 400 sélection vide, doublons dédupliqués). Le résultat est **éphémère** :
  aucune décision,
  aucun job ; « Use » ne fait que préremplir la forme cible, le Save existant reste la seule
  écriture. Un échec partiel renvoie 200 avec les propositions réussies ; 502 seulement si
  tous les modèles échouent. Chaque appel est journalisé (`analyst`, modèle/backend réels,
  coût, latence) et audité (`bible.synonyms_multi` avec les `llm_call_ids`).
- **Occurrences source** : `GET .../occurrences` scanne les segments source (jamais
  `segment_terms`), préfiltre par forme, confirme via l'index d'alias, applique les bornes
  de dates d'alias et renvoie une occurrence par segment. Le panneau charge par pages,
  affiche chapitre/segment, un extrait **ancré** (`match_start`/`match_end`, rendu `<mark>`
  sans HTML brut), un chip de statut de traduction optionnel, et les états vide/erreur/
  tronqué. `total` est plafonné et `truncated` signale l'arrêt anticipé.
- **Relecture de décision** : bouton éditeur « Re-evaluate this term » →
  `POST .../review`, qui réutilise les internes `reviewer`/conseil (rôle `reviewer`, sinon
  `judge`), construit la décision depuis la décision courante et les surcharges éventuelles,
  utilise la table complète des formes cibles pour les collisions et **n'écrit aucune
  décision**. L'UI affiche accord/désaccord, forme proposée, raison, correction du conseil,
  un « Use this form » de préremplissage et la mention explicite « advisory, no write » ;
  erreurs 400/404/409/502 mappées. Aucun appel LLM automatique après un Save.
- **Filtres et URL** : « Undecided only » et « Undefined gender only », persistés via
  `useSearchParams` (`?decision=&gender=`, valeurs par défaut supprimées, jamais écrites),
  avec un état vide propre au filtre et un libellé « Unknown/Undefined » pour le genre. Le
  compteur de genre inconnu utilise le même prédicat que le filtre.
- **Qualité des données** : onglet « Data quality » et `GET .../bible/quality` (lecteur),
  audit **read-only** borné (`QUALITY_SCAN_FORMS=200`, `QUALITY_SEGMENT_SCAN_CAP=20000`,
  `QUALITY_MAX_ISSUES=100`, 5 chapitres échantillonnés) groupé par entité : alias inutilisé,
  occurrence hors plage d'alias, décision après premier usage, script cible étranger au
  profil (`expected_scripts`, inerte si vide), alias imbriqué dans un mot plus long
  (profils sans frontières : ignoré), forme cible vide. Les formes partagées sont
  traitées prudemment, une cible `keep`/identité n'est pas signalée comme script
  étranger ; une troncature supprime les conclusions
  d'absence et reste visible. Aucun auto-fix, aucune écriture d'alias/décision. Limite
  assumée : le contrôle vérifie le **script**, pas la langue (une cible latine anglaise
  dans une œuvre française n'est pas signalée).

Preuves : `tests/web/test_bible.py` (multi-modèles, provenance, validation, échecs),
`tests/unit/test_review.py` (politique `meaningful`, relecture sans écriture, digest de
collisions), `tests/unit/test_occurrences.py` (bornes, dates, ancres),
`tests/unit/test_bible_quality.py`, `tests/web/test_bible_review_occurrences.py`,
`webui/tests/bible-multi-occurrences-review.test.tsx` et
`webui/tests/bible-detail-filters.test.tsx`.

## 9. Points d'attention

- **Concurrence d'édition** sur la bible : verrou optimiste (numéro de version en précondition sur `PATCH`) pour éviter les pertes entre deux éditeurs.
- **Coût de l'assistant synonymes** : chaque clic est un appel LLM tracé ; debounce + cache court par `(entity_id, version)` pour éviter les appels répétés identiques.
- **Le pré-passe n'est pas sous Temporal** : la pause/reprise de cette étape passe par l'exécuteur local ; si plus tard le pré-passe migre vers des activités Temporal, l'API ne change pas (invariant de la couche `orchestration`).
- **Conflit avec la doc actuelle** : `AGENTS.md` (table de stack, ligne UI) et `architecture.md` (« pas d'interface de relecture éditoriale ») sont contredits par cette demande — correction de doc faite en W5, sans toucher aux invariants 1–9 (la webui reste optionnelle : le pipeline s'exécute sans personne dans la boucle).
