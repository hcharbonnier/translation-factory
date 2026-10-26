# Checklist — Migration LLM vers LiteLLM SDK

Checklist **dédiée** au plan `docs/plan-migration-litellm.md` (proposition du
24/10/2026). Elle suit l'état d'avancement de cette migration ; l'état général du
projet reste dans `docs/CHECKLIST.md`.

Convention : `- [x]` fait · `- [ ]` à faire · `- [!]` alerte. Preuve = code +
test présents. Compteur de non-régression faisant foi : la suite actuelle
(1019 tests verts, 1 skip — 23/10) + `mypy --strict` + `ruff` + build webui +
`i18n:check` doit rester verte après chaque jalon.

## 0. Transversal (permanent)

- [ ] Non-régression maintenue à chaque jalon (suite, mypy, ruff, front)
- [ ] Invariants 1/6/9 tenus après bascule : `spec` avec `backend:<id>` (id stable),
      manifeste enrichi (`backend`, `config_version`), `llm_calls` complets
- [!] Invariant 5 requalifié en **responsabilité admin** (plus de code de détection)
      → `AGENTS.md` à mettre à jour (M6), sans casser l'engagement projet

## 1. Décisions à valider avant implémentation

- [x] Décisions **D-M1 à D-M28** actées (revues des 23–24/10) — implémentation
      lancée le 25/10, ce qui vaut validation des décisions ; les écarts
      d'exécution sont tracés dans chaque jalon
- [x] **Contenu des cartes-guide** (annexe 2) : pour les 9 rôles — qualités
      attendues, thinking typique, note méthodologique du `judge` (§14.10) —
      **proposé** le 24/10 (recommandations SOTA), révision opérateur non bloquante
- [x] **Exception `FACTORY_SECRET_KEY`** (reste en `.env`) confirmée — signalé le
      24/10 : la clé de chiffrement ne peut pas vivre dans la base qu'elle protège

## 2. M1 — Socle données ✅ (25/10)

- [x] Tables `llm_backends`, `llm_models`, `llm_roles`, `app_settings`,
      `llm_config_versions` (migration `0015`)
- [x] `llm/secrets.py` (Fernet, `FACTORY_SECRET_KEY`, `hint`, rotation)
- [x] `llm/config_store.py` (load/save/effective, `spec` avec `backend:`,
      `SETTING_SCHEMAS` — types, défauts, bornes (D-M26))
- [x] `cryptography` en dépendance
- [x] Tests : `test_secrets.py`, `test_config_store.py` verts
      (1066 verts, 1 skip — suite complète non régressée)

## 3. M2 — Résolution + suppressions ✅ (25/10)

- [x] `ModelsConfig` depuis la base ; `RoleConfig.backend_id` ; `fallback` supprimé
      (champ de rôles, `gateway.models_to_try`, batch, schemas, manifeste,
      `models.yaml`) — retries conservés, **jamais** de bascule de modèle (D-M17)
- [x] Stack de conflits de famille **supprimée** (annexe 1b) + tests associés
- [x] Les 16 `load_models(...)` remplacés par le service
      (`config_store.resolve_models` ; `GatewayFactory` asynchrone, config
      résolue par run — jamais de copie périmée, §12)
- [x] `models.yaml` = repli de démarrage seulement (lecture seule) — bascule
      atomique vers la base quand les 9 rôles sont assignés (§8.6) ;
      `runs.config_version` + manifeste enrichi (migration `0016`, §3.2)
- [x] Tests : 1041 verts, 1 skip (périmètre restant non régressé)

## 4. M3 — API ✅ (25/10)

- [x] §6.1 backends : CRUD, test, modèles (ajout manuel, refresh, 409 si utilisé)
- [x] §6.2 rôles : PUT structurel, test, impact ; aucun endpoint de conflits ;
      rôles non assignés visibles (`assigned`, carte-guide `guide_key`)
- [x] §6.3 paramètres d'application (`app_settings`, ex-`.env`) — formulaire
      généré depuis `SETTING_SCHEMAS`
- [x] §6.4 catalogue / import / export / versions / secrets
- [x] Audit (`llm.*`, **jamais** de secret) ; `llm_calls.backend_id` (migration `0016`)
- [x] Manifeste enrichi (`backend_id`, `config_version`) ; anciens manifestes lisibles
- [x] Tests web verts (`test_llm_config.py` réécrit, `test_config_import.py`) —
      1052 verts, 1 skip

*Écarts assumés (signalés) : le basculement de config est atomique sur les 9
rôles assignés (une config partielle n'est jamais active) ; la « lecture
seule » de §8.6 vaut pour l'écriture des rôles tant qu'aucun backend n'existe
(les autres écritures sont le chemin de sortie du repli) ; le registre LiteLLM
enrichit le catalogue au jalon M5. Note : les deux premiers écarts sont
**supersédés** par l'amendement du 25/10 (§10) — plus de repli fichier, une
config partielle est visible et chaque rôle manquant échoue à l'appel.*

## 5. M4 — UI (partie admin) ✅ (25/10)

- [x] Écran **Backends** (provider registre, protocole, clé write-only,
      en-têtes clé/valeur, test, 409 si utilisé)
- [x] Écran **Modèles** (ajout libre, profil de thinking **choisi parmi les options
      publiées par le provider** — coût carte SDK en lecture seule au jalon M5,
      la source `model_cost` n'existe pas encore)
- [x] Écran **Rôles** (cartes-guide annexe 2, saisie libre, aperçu d'impact,
      confirmation, plus de champ « repli »)
- [x] Écran **Réglages** (ex-`.env`, §6.3) + bandeau « mode dev/test » (D-M13)
- [x] i18n EN/FR + sujets d'aide (`locales/parts/73-models.*`) ; `i18n:check` vert
- [x] Retouches `AuditPage` / `SystemPage` / santé (`N backends · N rôles · config vN`)
- [x] Build front vert (`tsc --noEmit` + `vite build`) ; suite backend verte
      (1052 verts, 1 skip)

## 6. M5 — SDK LiteLLM ✅ (25/10)

- [x] `litellm==1.106.3` épinglé (`pyproject.toml` + `uv.lock`) ;
      `llm/client.py` (`acompletion` / `responses`, `LlmGateway` = enveloppe) —
      **la version `0.106.3` du plan n'existait pas sur PyPI : la version visée
      était `1.106.3`**
- [x] Callbacks → `llm_calls` (tentatives échouées incluses) : callback d'échec
      du SDK branché (`AttemptJournal`, `metadata.factory_attempt`) ; chemin stub
      = journalisation applicative d'issue
- [x] Coût natif (`litellm.completion_cost`) ; hors carte / local = 0 $ (D-M22)
- [x] Params de thinking maison **supprimés** (annexe 1c) : leviers natifs
      (`thinking` objet, `reasoning_effort`), valeurs passées telles quelles ;
      cas locaux = `extra_headers` du backend (D-M21)
- [x] Prix maison **supprimés** (annexe 1d) : `ModelPrice`, `estimate_cost`,
      section `pricing` ; coût = carte du SDK (`model_cost`, exposée en lecture
      seule sur l'écran Modèles — `sdk_card`)
- [x] Client batch maison **supprimé** (annexe 1e) : pré-passe map en appels
      unitaires ; `gateway.batch` toujours `None`
- [x] Retries applicatifs **supprimés** (annexe 1f, D-M25) : `num_retries` SDK
      par appel, aucune politique applicative, aucun backoff maison
- [x] Manifeste : version SDK dans `runs.config.litellm` (§5.5, garde-fou 3)
- [x] Multi-backend : chaque appel porte son `api_base` / clé / en-têtes
      (`connection_for`, clé déchiffrée à la volée — jamais journalisée)
- [x] Tests à la frontière SDK (`test_llm_client.py`, 19 tests) + comparaison
      avant/après sur corpus de requêtes (`test_sdk_params_match_the_httpx_request_corpus`)
- [x] Non-régression : 990 verts, 1 skip ; `mypy --strict` + `ruff` verts ;
      build front vert

*Écarts assumés (signalés) : la journalisation des tentatives SDK reste
simplifiée (callback d'échec + issue applicative, pas de double comptage) ;
`litellm.responses` (protocole OpenAI Responses) est branché mais son parsing
reste à valider sur un fournisseur réel (§14.1, point ouvert).*

## 7. M6 — Bascule ✅ partiellement (25/10)

- [x] Import `models.yaml` (sans `fallback`, sans `pricing`) — §8.1–8.4, avec
      reprise des réglages `.env` dans `app_settings` (§8.5) et
      `OPENAI_MODEL` → `dev_override_model` (D-M13)
- [x] Export JSON (sans secret) versionnable
- [x] `.env.example` réduit à `FACTORY_DB_URL` + `FACTORY_SECRET_KEY` (§6.3) ;
      `docker-compose.yml` nettoyé (variables de connexion **supprimées**
      après import, D-M27) ; réglages applicatifs lus depuis `app_settings`
      (`effective_settings`, la base prime sur `.env`)
- [x] Docs : `AGENTS.md` (invariant 5 requalifié, stack LiteLLM, accès LLM),
      `CHECKLIST.md` §6 (décision « non retenu » supersédée), `rapport.md` §8
      (« hors UI assumé » supersédé) ; reste à faire : `architecture.md`,
      `deployment.md` (inventaire des variables)
- [x] Invalidation de masse **annoncée** (rayon d'impact, §7.4) ; badge
      « corpus déprécié » + relance **facultative** (D-M24) :
      `GET /api/works/{id}/config-drift` + bannière sur la fiche œuvre
- [ ] Run de bout en bout sur la configuration saisie en webui + **pilote de coût sur
      20 chapitres** (D-M28) — **action opérateur** : nécessite une œuvre réelle
      et un budget LLM ; protocole dans le plan §11 (M6)

## 8. Suppressions (annexe 1) ✅

- [x] a) Modèle de repli (`fallback`) — M2
- [x] b) Stack de conflits de famille — M2
- [x] c) Params de thinking maison — M5
- [x] d) Carte de prix maison — M5
- [x] e) Client batch maison — M5
- [x] f) Retries applicatifs (D-M25) — M5

## 9. Points restant à vérifier (§14)

- [ ] 1. Surface SDK exacte sur `/responses` (corps, efforts par modèle) —
      branché (`litellm.aresponses` + parsing `output`) mais **à valider sur un
      fournisseur réel**
- [ ] 4. Forme des options de thinking publiées (`supported_parameters`) —
      registre `reasoning_options` en place ; croisement `models.dev` à faire
- [ ] 5. Rendu des coûts à paliers (délégué au SDK)
- [ ] 6. TTL du cache catalogue — le rafraîchissement est manuel (pas de TTL)
- [x] 7. Rendu des anciens manifestes (avec `fallback`) sur la page Provenance —
      les deux formes sont lisibles (JSON tel quel)
- [x] 8. Placement de l'écran : `/models` dans le rail (section « Opérations »)
- [x] 9. Motif d'audit des changements de rôle : **facultatif** (`reason`
      optionnel, journalisé)

*Tranchés / clos (mémoire) : batch natif du SDK (§14.2) · callbacks assumés natifs
(§14.3) · épinglage de version de modèle inutile (D-M18) · escalade réservée aux
profils à efforts (D-M20) · JSON SQLite/PostgreSQL hors sujet · retries
exclusivement SDK (D-M25) · schéma typé `app_settings` (D-M26) · variables de
connexion `.env` supprimées (D-M27) · invalidation visuelle facultative (D-M24) ·
pilote de coût 20 chapitres (D-M28) · cartes-guide proposées (annexe 2).*

## 10. Amendement du 25/10 — suppression totale de `models.yaml` (D-M29) ✅

Décision : `models.yaml` est **supprimé entièrement** (fichier, repli de
démarrage, import YAML + écran/API) — backends, modèles et rôles se
configurent **uniquement** par la webui ; la base est la seule source.
**D-M2 abrogé.**

- [x] `models.yaml` supprimé (fichier + `COPY` Dockerfile) ; `models.yaml.local`
      (hors dépôt) n'est plus lu par rien
- [x] Repli de démarrage supprimé (ex-§8.6) : `config_source`/`yaml_fallback`
      remplacés par `config_ready` (9 rôles assignés) ; bannière « Configuration
      incomplète » (locales EN/FR, `i18n:check` vert) ; un rôle non assigné
      échoue avec un message explicite (`ModelsConfig.get`)
- [x] Import YAML supprimé : `POST /api/llm/import`, `import_models_yaml`,
      `_converge_thinking`, `roles.load_models`/`parse_models`/`_load_role`,
      écran d'import (webui), types associés (`ConfigImportOut`,
      `LlmImportResult`) ; `GET /api/llm/export` (sans secret) reste
- [x] Résolution unifiée : `effective_models` (base seule) remplace
      `resolve_models` sur les 17 sites de lecture ; réglages applicatifs
      inchangés (base prime sur `.env`, D-M23)
- [x] Tests : replis/import supprimés ; `test_roles.py` réécrit (modèle en
      mémoire, validation d'entrée couverte par `test_config_store.py`) ;
      export sans secret déplacé dans `test_llm_config.py` ; seeding web
      (`seed_llm_config`) pour les routes résolvant un rôle — **981 verts,
      1 skip** ; `mypy --strict` + `ruff` + build webui verts
- [x] Docs : plan (D-M29, §0.16–17, §3.4, §6.4, §8, §10, §11, §12, §15),
      `AGENTS.md`, `README.md`, `architecture.md` (note de mise à jour),
      `deployment.md`, `CHECKLIST.md` §6, `.env.example`, `docker-compose.yml`

Reste (M6, inchangé) : run de bout en bout + **pilote de coût sur 20 chapitres**
(action opérateur) — sur la configuration saisie en webui.

## 11. Amendement du 25/10 — UX des backends par presets (D-M30) ✅

Décision : l'écran « Backends » **propose les backends connus du SDK
LiteLLM** (registre curé : provider, endpoint, protocole pré-remplis et
verrouillés) ; la **configuration custom** (adresse libre, protocole,
en-têtes, clé provider) n'est ouverte que sur l'entrée **« OpenAI
Compatible »**. Les presets auto-hébergés (Ollama, vLLM, LM Studio) gardent
leur adresse de service éditable — paramètre de déploiement, comme la clé.

- [x] Registre de presets : `factory/llm/presets.py` (20 presets hébergés +
      3 auto-hébergés + custom), clés de registre LiteLLM vérifiées
- [x] API : `GET /api/llm/provider-presets` (lecture `reader`) ;
      `ProviderPresetOut` (§6.1)
- [x] Webui : sélecteur de backend connu dans le formulaire de création ;
      champs verrouillés pour les presets (provider/protocole/adresse
      affichés en résumé), formulaire custom complet réservé à
      « OpenAI Compatible » ; i18n EN/FR (`i18n:check` vert)
- [x] Tests : `tests/unit/test_presets.py` (6) + endpoint dans
      `tests/web/test_llm_config.py` — **988 verts, 1 skip** ; `mypy --strict`
      (src) + `ruff` + build webui verts

## 12. Correctifs post-bascule (25/10) ?

- [x] Formulaire Backends : le garde `headers === null` bloquait **tout** preset
      (OpenRouter�) avec l'aide du champ en guise d'erreur ; `parseHeaders`
      distingue d�sormais � vide � (aucun en-t�te) de � mal form� � (erreur
      explicite `models.backends.form.headers_error`)
- [x] Cl� ma�tresse : �tats distincts (`ok` / `missing` / `placeholder` /
      `too_short`) de bout en bout � `master_key_state()` + messages
      `master_key_problem()` (� trop faible : au moins N caract�res � au lieu
      d'un � absente � faux quand la cl� existe mais est trop courte),
      `GET /api/llm/secrets/status` expose l'�tat, **banni�re webui** en t�te
      de l'�cran Mod�les + panneau � Cl�s API � �tat-aware ; bouton rotation
      d�sactiv� hors `ok`

## 13. Ergonomie catalogue et m�tadonn�es publi�es (26/10) ?

- [x] **Enrichissement des m�tadonn�es publi�es** (�5.3, ouvert �14.1-4) : au
      refresh, chaque mod�le re�oit `reasoning_options` (forme D-M16), contexte
      et sortie structur�e d�riv�s de `models.dev` (croisement, cache TTL 24 h,
      best effort) puis du listing fournisseur (`supported_parameters`, OpenRouter) ;
      prix du listing / de `models.dev` affich�s en **information** (`published_card`,
      D-M22 inchang� : la facturation reste sur la carte du SDK). Compl�ment des
      mod�les d�j� enregistr�s au refresh suivant � les cases vides seulement,
      jamais les choix de l'admin (D-M7). Fin du � No published options �
      cost $0 � sur tout le catalogue OpenRouter.
- [x] Repli de la carte du SDK sur le nom sans pr�fixe fournisseur
      (`google/gemini-2.5-pro` ? `gemini-2.5-pro`).
- [x] `_check_thinking` : un profil `effort` sans valeurs �num�r�es accepte la
      saisie libre (envoy�e telle quelle, �7.2) ; seule une liste publi�e
      restreint les choix (D-M16).
- [x] Page Mod�les : filtre par mots-cl�s (un ou plusieurs mots, ET), mod�les
      ajout�s � la main list�s en premier, boutons **Modifier** / **Supprimer**,
      formulaire d'ajout avec un seul bouton **Ajouter** (mode �dition :
      Enregistrer + Annuler).
- [x] Page R�les : s�lecteur unique � nom backend - nom mod�le � sur le
      catalogue enregistr� (tous backends) � le couple backend/mod�le ne se
      choisit plus s�par�ment.
