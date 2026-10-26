# Checklist â€” Migration LLM vers LiteLLM SDK

Checklist **dÃ©diÃ©e** au plan `docs/plan-migration-litellm.md` (proposition du
24/10/2026). Elle suit l'Ã©tat d'avancement de cette migration ; l'Ã©tat gÃ©nÃ©ral du
projet reste dans `docs/CHECKLIST.md`.

Convention : `- [x]` fait Â· `- [ ]` Ã  faire Â· `- [!]` alerte. Preuve = code +
test prÃ©sents. Compteur de non-rÃ©gression faisant foi : la suite actuelle
(1019 tests verts, 1 skip â€” 23/10) + `mypy --strict` + `ruff` + build webui +
`i18n:check` doit rester verte aprÃ¨s chaque jalon.

## 0. Transversal (permanent)

- [ ] Non-rÃ©gression maintenue Ã  chaque jalon (suite, mypy, ruff, front)
- [ ] Invariants 1/6/9 tenus aprÃ¨s bascule : `spec` avec `backend:<id>` (id stable),
      manifeste enrichi (`backend`, `config_version`), `llm_calls` complets
- [!] Invariant 5 requalifiÃ© en **responsabilitÃ© admin** (plus de code de dÃ©tection)
      â†’ `AGENTS.md` Ã  mettre Ã  jour (M6), sans casser l'engagement projet

## 1. DÃ©cisions Ã  valider avant implÃ©mentation

- [x] DÃ©cisions **D-M1 Ã  D-M28** actÃ©es (revues des 23â€“24/10) â€” implÃ©mentation
      lancÃ©e le 25/10, ce qui vaut validation des dÃ©cisions ; les Ã©carts
      d'exÃ©cution sont tracÃ©s dans chaque jalon
- [x] **Contenu des cartes-guide** (annexe 2) : pour les 9 rÃ´les â€” qualitÃ©s
      attendues, thinking typique, note mÃ©thodologique du `judge` (Â§14.10) â€”
      **proposÃ©** le 24/10 (recommandations SOTA), rÃ©vision opÃ©rateur non bloquante
- [x] **Exception `FACTORY_SECRET_KEY`** (reste en `.env`) confirmÃ©e â€” signalÃ© le
      24/10 : la clÃ© de chiffrement ne peut pas vivre dans la base qu'elle protÃ¨ge

## 2. M1 â€” Socle donnÃ©es âœ… (25/10)

- [x] Tables `llm_backends`, `llm_models`, `llm_roles`, `app_settings`,
      `llm_config_versions` (migration `0015`)
- [x] `llm/secrets.py` (Fernet, `FACTORY_SECRET_KEY`, `hint`, rotation)
- [x] `llm/config_store.py` (load/save/effective, `spec` avec `backend:`,
      `SETTING_SCHEMAS` â€” types, dÃ©fauts, bornes (D-M26))
- [x] `cryptography` en dÃ©pendance
- [x] Tests : `test_secrets.py`, `test_config_store.py` verts
      (1066 verts, 1 skip â€” suite complÃ¨te non rÃ©gressÃ©e)

## 3. M2 â€” RÃ©solution + suppressions âœ… (25/10)

- [x] `ModelsConfig` depuis la base ; `RoleConfig.backend_id` ; `fallback` supprimÃ©
      (champ de rÃ´les, `gateway.models_to_try`, batch, schemas, manifeste,
      `models.yaml`) â€” retries conservÃ©s, **jamais** de bascule de modÃ¨le (D-M17)
- [x] Stack de conflits de famille **supprimÃ©e** (annexe 1b) + tests associÃ©s
- [x] Les 16 `load_models(...)` remplacÃ©s par le service
      (`config_store.resolve_models` ; `GatewayFactory` asynchrone, config
      rÃ©solue par run â€” jamais de copie pÃ©rimÃ©e, Â§12)
- [x] `models.yaml` = repli de dÃ©marrage seulement (lecture seule) â€” bascule
      atomique vers la base quand les 9 rÃ´les sont assignÃ©s (Â§8.6) ;
      `runs.config_version` + manifeste enrichi (migration `0016`, Â§3.2)
- [x] Tests : 1041 verts, 1 skip (pÃ©rimÃ¨tre restant non rÃ©gressÃ©)

## 4. M3 â€” API âœ… (25/10)

- [x] Â§6.1 backends : CRUD, test, modÃ¨les (ajout manuel, refresh, 409 si utilisÃ©)
- [x] Â§6.2 rÃ´les : PUT structurel, test, impact ; aucun endpoint de conflits ;
      rÃ´les non assignÃ©s visibles (`assigned`, carte-guide `guide_key`)
- [x] Â§6.3 paramÃ¨tres d'application (`app_settings`, ex-`.env`) â€” formulaire
      gÃ©nÃ©rÃ© depuis `SETTING_SCHEMAS`
- [x] Â§6.4 catalogue / import / export / versions / secrets
- [x] Audit (`llm.*`, **jamais** de secret) ; `llm_calls.backend_id` (migration `0016`)
- [x] Manifeste enrichi (`backend_id`, `config_version`) ; anciens manifestes lisibles
- [x] Tests web verts (`test_llm_config.py` rÃ©Ã©crit, `test_config_import.py`) â€”
      1052 verts, 1 skip

*Ã‰carts assumÃ©s (signalÃ©s) : le basculement de config est atomique sur les 9
rÃ´les assignÃ©s (une config partielle n'est jamais active) ; la Â« lecture
seule Â» de Â§8.6 vaut pour l'Ã©criture des rÃ´les tant qu'aucun backend n'existe
(les autres Ã©critures sont le chemin de sortie du repli) ; le registre LiteLLM
enrichit le catalogue au jalon M5. Note : les deux premiers Ã©carts sont
**supersÃ©dÃ©s** par l'amendement du 25/10 (Â§10) â€” plus de repli fichier, une
config partielle est visible et chaque rÃ´le manquant Ã©choue Ã  l'appel.*

## 5. M4 â€” UI (partie admin) âœ… (25/10)

- [x] Ã‰cran **Backends** (provider registre, protocole, clÃ© write-only,
      en-tÃªtes clÃ©/valeur, test, 409 si utilisÃ©)
- [x] Ã‰cran **ModÃ¨les** (ajout libre, profil de thinking **choisi parmi les options
      publiÃ©es par le provider** â€” coÃ»t carte SDK en lecture seule au jalon M5,
      la source `model_cost` n'existe pas encore)
- [x] Ã‰cran **RÃ´les** (cartes-guide annexe 2, saisie libre, aperÃ§u d'impact,
      confirmation, plus de champ Â« repli Â»)
- [x] Ã‰cran **RÃ©glages** (ex-`.env`, Â§6.3) + bandeau Â« mode dev/test Â» (D-M13)
- [x] i18n EN/FR + sujets d'aide (`locales/parts/73-models.*`) ; `i18n:check` vert
- [x] Retouches `AuditPage` / `SystemPage` / santÃ© (`N backends Â· N rÃ´les Â· config vN`)
- [x] Build front vert (`tsc --noEmit` + `vite build`) ; suite backend verte
      (1052 verts, 1 skip)

## 6. M5 â€” SDK LiteLLM âœ… (25/10)

- [x] `litellm==1.106.3` Ã©pinglÃ© (`pyproject.toml` + `uv.lock`) ;
      `llm/client.py` (`acompletion` / `responses`, `LlmGateway` = enveloppe) â€”
      **la version `0.106.3` du plan n'existait pas sur PyPI : la version visÃ©e
      Ã©tait `1.106.3`**
- [x] Callbacks â†’ `llm_calls` (tentatives Ã©chouÃ©es incluses) : callback d'Ã©chec
      du SDK branchÃ© (`AttemptJournal`, `metadata.factory_attempt`) ; chemin stub
      = journalisation applicative d'issue
- [x] CoÃ»t natif (`litellm.completion_cost`) ; hors carte / local = 0 $ (D-M22)
- [x] Params de thinking maison **supprimÃ©s** (annexe 1c) : leviers natifs
      (`thinking` objet, `reasoning_effort`), valeurs passÃ©es telles quelles ;
      cas locaux = `extra_headers` du backend (D-M21)
- [x] Prix maison **supprimÃ©s** (annexe 1d) : `ModelPrice`, `estimate_cost`,
      section `pricing` ; coÃ»t = carte du SDK (`model_cost`, exposÃ©e en lecture
      seule sur l'Ã©cran ModÃ¨les â€” `sdk_card`)
- [x] Client batch maison **supprimÃ©** (annexe 1e) : prÃ©-passe map en appels
      unitaires ; `gateway.batch` toujours `None`
- [x] Retries applicatifs **supprimÃ©s** (annexe 1f, D-M25) : `num_retries` SDK
      par appel, aucune politique applicative, aucun backoff maison
- [x] Manifeste : version SDK dans `runs.config.litellm` (Â§5.5, garde-fou 3)
- [x] Multi-backend : chaque appel porte son `api_base` / clÃ© / en-tÃªtes
      (`connection_for`, clÃ© dÃ©chiffrÃ©e Ã  la volÃ©e â€” jamais journalisÃ©e)
- [x] Tests Ã  la frontiÃ¨re SDK (`test_llm_client.py`, 19 tests) + comparaison
      avant/aprÃ¨s sur corpus de requÃªtes (`test_sdk_params_match_the_httpx_request_corpus`)
- [x] Non-rÃ©gression : 990 verts, 1 skip ; `mypy --strict` + `ruff` verts ;
      build front vert

*Ã‰carts assumÃ©s (signalÃ©s) : la journalisation des tentatives SDK reste
simplifiÃ©e (callback d'Ã©chec + issue applicative, pas de double comptage) ;
`litellm.responses` (protocole OpenAI Responses) est branchÃ© mais son parsing
reste Ã  valider sur un fournisseur rÃ©el (Â§14.1, point ouvert).*

## 7. M6 â€” Bascule âœ… partiellement (25/10)

- [x] Import `models.yaml` (sans `fallback`, sans `pricing`) â€” Â§8.1â€“8.4, avec
      reprise des rÃ©glages `.env` dans `app_settings` (Â§8.5) et
      `OPENAI_MODEL` â†’ `dev_override_model` (D-M13)
- [x] Export JSON (sans secret) versionnable
- [x] `.env.example` rÃ©duit Ã  `FACTORY_DB_URL` + `FACTORY_SECRET_KEY` (Â§6.3) ;
      `docker-compose.yml` nettoyÃ© (variables de connexion **supprimÃ©es**
      aprÃ¨s import, D-M27) ; rÃ©glages applicatifs lus depuis `app_settings`
      (`effective_settings`, la base prime sur `.env`)
- [x] Docs : `AGENTS.md` (invariant 5 requalifiÃ©, stack LiteLLM, accÃ¨s LLM),
      `CHECKLIST.md` Â§6 (dÃ©cision Â« non retenu Â» supersÃ©dÃ©e), `rapport.md` Â§8
      (Â« hors UI assumÃ© Â» supersÃ©dÃ©) ; reste Ã  faire : `architecture.md`,
      `deployment.md` (inventaire des variables)
- [x] Invalidation de masse **annoncÃ©e** (rayon d'impact, Â§7.4) ; badge
      Â« corpus dÃ©prÃ©ciÃ© Â» + relance **facultative** (D-M24) :
      `GET /api/works/{id}/config-drift` + banniÃ¨re sur la fiche Å“uvre
- [ ] Run de bout en bout sur la configuration saisie en webui + **pilote de coÃ»t sur
      20 chapitres** (D-M28) â€” **action opÃ©rateur** : nÃ©cessite une Å“uvre rÃ©elle
      et un budget LLM ; protocole dans le plan Â§11 (M6)

## 8. Suppressions (annexe 1) âœ…

- [x] a) ModÃ¨le de repli (`fallback`) â€” M2
- [x] b) Stack de conflits de famille â€” M2
- [x] c) Params de thinking maison â€” M5
- [x] d) Carte de prix maison â€” M5
- [x] e) Client batch maison â€” M5
- [x] f) Retries applicatifs (D-M25) â€” M5

## 9. Points restant Ã  vÃ©rifier (Â§14)

- [ ] 1. Surface SDK exacte sur `/responses` (corps, efforts par modÃ¨le) â€”
      branchÃ© (`litellm.aresponses` + parsing `output`) mais **Ã  valider sur un
      fournisseur rÃ©el**
- [ ] 4. Forme des options de thinking publiÃ©es (`supported_parameters`) â€”
      registre `reasoning_options` en place ; croisement `models.dev` Ã  faire
- [ ] 5. Rendu des coÃ»ts Ã  paliers (dÃ©lÃ©guÃ© au SDK)
- [ ] 6. TTL du cache catalogue â€” le rafraÃ®chissement est manuel (pas de TTL)
- [x] 7. Rendu des anciens manifestes (avec `fallback`) sur la page Provenance â€”
      les deux formes sont lisibles (JSON tel quel)
- [x] 8. Placement de l'Ã©cran : `/models` dans le rail (section Â« OpÃ©rations Â»)
- [x] 9. Motif d'audit des changements de rÃ´le : **facultatif** (`reason`
      optionnel, journalisÃ©)

*TranchÃ©s / clos (mÃ©moire) : batch natif du SDK (Â§14.2) Â· callbacks assumÃ©s natifs
(Â§14.3) Â· Ã©pinglage de version de modÃ¨le inutile (D-M18) Â· escalade rÃ©servÃ©e aux
profils Ã  efforts (D-M20) Â· JSON SQLite/PostgreSQL hors sujet Â· retries
exclusivement SDK (D-M25) Â· schÃ©ma typÃ© `app_settings` (D-M26) Â· variables de
connexion `.env` supprimÃ©es (D-M27) Â· invalidation visuelle facultative (D-M24) Â·
pilote de coÃ»t 20 chapitres (D-M28) Â· cartes-guide proposÃ©es (annexe 2).*

## 10. Amendement du 25/10 â€” suppression totale de `models.yaml` (D-M29) âœ…

DÃ©cision : `models.yaml` est **supprimÃ© entiÃ¨rement** (fichier, repli de
dÃ©marrage, import YAML + Ã©cran/API) â€” backends, modÃ¨les et rÃ´les se
configurent **uniquement** par la webui ; la base est la seule source.
**D-M2 abrogÃ©.**

- [x] `models.yaml` supprimÃ© (fichier + `COPY` Dockerfile) ; `models.yaml.local`
      (hors dÃ©pÃ´t) n'est plus lu par rien
- [x] Repli de dÃ©marrage supprimÃ© (ex-Â§8.6) : `config_source`/`yaml_fallback`
      remplacÃ©s par `config_ready` (9 rÃ´les assignÃ©s) ; banniÃ¨re Â« Configuration
      incomplÃ¨te Â» (locales EN/FR, `i18n:check` vert) ; un rÃ´le non assignÃ©
      Ã©choue avec un message explicite (`ModelsConfig.get`)
- [x] Import YAML supprimÃ© : `POST /api/llm/import`, `import_models_yaml`,
      `_converge_thinking`, `roles.load_models`/`parse_models`/`_load_role`,
      Ã©cran d'import (webui), types associÃ©s (`ConfigImportOut`,
      `LlmImportResult`) ; `GET /api/llm/export` (sans secret) reste
- [x] RÃ©solution unifiÃ©e : `effective_models` (base seule) remplace
      `resolve_models` sur les 17 sites de lecture ; rÃ©glages applicatifs
      inchangÃ©s (base prime sur `.env`, D-M23)
- [x] Tests : replis/import supprimÃ©s ; `test_roles.py` rÃ©Ã©crit (modÃ¨le en
      mÃ©moire, validation d'entrÃ©e couverte par `test_config_store.py`) ;
      export sans secret dÃ©placÃ© dans `test_llm_config.py` ; seeding web
      (`seed_llm_config`) pour les routes rÃ©solvant un rÃ´le â€” **981 verts,
      1 skip** ; `mypy --strict` + `ruff` + build webui verts
- [x] Docs : plan (D-M29, Â§0.16â€“17, Â§3.4, Â§6.4, Â§8, Â§10, Â§11, Â§12, Â§15),
      `AGENTS.md`, `README.md`, `architecture.md` (note de mise Ã  jour),
      `deployment.md`, `CHECKLIST.md` Â§6, `.env.example`, `docker-compose.yml`

Reste (M6, inchangÃ©) : run de bout en bout + **pilote de coÃ»t sur 20 chapitres**
(action opÃ©rateur) â€” sur la configuration saisie en webui.

## 11. Amendement du 25/10 â€” UX des backends par presets (D-M30) âœ…

DÃ©cision : l'Ã©cran Â« Backends Â» **propose les backends connus du SDK
LiteLLM** (registre curÃ© : provider, endpoint, protocole prÃ©-remplis et
verrouillÃ©s) ; la **configuration custom** (adresse libre, protocole,
en-tÃªtes, clÃ© provider) n'est ouverte que sur l'entrÃ©e **Â« OpenAI
Compatible Â»**. Les presets auto-hÃ©bergÃ©s (Ollama, vLLM, LM Studio) gardent
leur adresse de service Ã©ditable â€” paramÃ¨tre de dÃ©ploiement, comme la clÃ©.

- [x] Registre de presets : `factory/llm/presets.py` (20 presets hÃ©bergÃ©s +
      3 auto-hÃ©bergÃ©s + custom), clÃ©s de registre LiteLLM vÃ©rifiÃ©es
- [x] API : `GET /api/llm/provider-presets` (lecture `reader`) ;
      `ProviderPresetOut` (Â§6.1)
- [x] Webui : sÃ©lecteur de backend connu dans le formulaire de crÃ©ation ;
      champs verrouillÃ©s pour les presets (provider/protocole/adresse
      affichÃ©s en rÃ©sumÃ©), formulaire custom complet rÃ©servÃ© Ã 
      Â« OpenAI Compatible Â» ; i18n EN/FR (`i18n:check` vert)
- [x] Tests : `tests/unit/test_presets.py` (6) + endpoint dans
      `tests/web/test_llm_config.py` â€” **988 verts, 1 skip** ; `mypy --strict`
      (src) + `ruff` + build webui verts

## 12. Correctifs post-bascule (25/10) ?

- [x] Formulaire Backends : le garde `headers === null` bloquait **tout** preset
      (OpenRouter…) avec l'aide du champ en guise d'erreur ; `parseHeaders`
      distingue désormais « vide » (aucun en-tête) de « mal formé » (erreur
      explicite `models.backends.form.headers_error`)
- [x] Clé maîtresse : états distincts (`ok` / `missing` / `placeholder` /
      `too_short`) de bout en bout — `master_key_state()` + messages
      `master_key_problem()` (« trop faible : au moins N caractères » au lieu
      d'un « absente » faux quand la clé existe mais est trop courte),
      `GET /api/llm/secrets/status` expose l'état, **bannière webui** en tête
      de l'écran Modèles + panneau « Clés API » état-aware ; bouton rotation
      désactivé hors `ok`

## 13. Ergonomie catalogue et métadonnées publiées (26/10) ?

- [x] **Enrichissement des métadonnées publiées** (§5.3, ouvert §14.1-4) : au
      refresh, chaque modèle reçoit `reasoning_options` (forme D-M16), contexte
      et sortie structurée dérivés de `models.dev` (croisement, cache TTL 24 h,
      best effort) puis du listing fournisseur (`supported_parameters`, OpenRouter) ;
      prix du listing / de `models.dev` affichés en **information** (`published_card`,
      D-M22 inchangé : la facturation reste sur la carte du SDK). Complément des
      modèles déjà enregistrés au refresh suivant — les cases vides seulement,
      jamais les choix de l'admin (D-M7). Fin du « No published options …
      cost $0 » sur tout le catalogue OpenRouter.
- [x] Repli de la carte du SDK sur le nom sans préfixe fournisseur
      (`google/gemini-2.5-pro` ? `gemini-2.5-pro`).
- [x] `_check_thinking` : un profil `effort` sans valeurs énumérées accepte la
      saisie libre (envoyée telle quelle, §7.2) ; seule une liste publiée
      restreint les choix (D-M16).
- [x] Page Modèles : filtre par mots-clés (un ou plusieurs mots, ET), modèles
      ajoutés à la main listés en premier, boutons **Modifier** / **Supprimer**,
      formulaire d'ajout avec un seul bouton **Ajouter** (mode édition :
      Enregistrer + Annuler).
- [x] Page Rôles : sélecteur unique « nom backend - nom modèle » sur le
      catalogue enregistré (tous backends) — le couple backend/modèle ne se
      choisit plus séparément.

## 15. Correctifs du 26/10 — édition modèle, paliers SDK, défaut rôles ?

- [x] **Édition d'un modèle dans un layout dédié** : le formulaire en grille au
      bas de la page est remplacé par un **dialogue sectionné** (Identité ·
      Contexte et sortie structurée · Thinking · Coûts en lecture seule) —
      ajout et édition partagent ce dialogue (bouton « Ajouter un modèle » dans
      l'en-tête de la liste, comme la page Backends)
- [x] **Thinking effort = liste de chaînes** quand le SDK LiteLLM connaît les
      paliers du modèle (`reasoning_effort_levels`, carte `model_cost`) : le
      champ devient une liste de sélection, les paliers deviennent les valeurs
      publiées (`catalog.apply_effort_values`, D-M16) et donc le domaine validé
      (`_check_thinking`) ; à défaut les valeurs déjà publiées, sinon saisie
      libre (§7.2). Complétion au refresh uniquement sur **case vide**
      (profil `effort` sans valeurs, admin non exprimé)
- [x] **Rôles : défaut « Structured output » = `json_schema`** quand le modèle
      le permet (disponibilité effective publiée ou carte SDK, exposée par
      `GET /api/llm/catalog`) ; un réglage explicite de l'admin n'est jamais
      écrasé (`outputTouched`)
- [x] Tests : `test_apply_effort_values_publishes_the_sdk_levels`,
      `test_enrich_fields_folds_the_sdk_effort_levels` ; `i18n:check` +
      build webui + suite verts

*Retouches après revue opérateur (26/10) :* titre « Modèles » (ex-« Modèles
ajoutés ») ; colonne **Fournisseur** (carte SDK, repli provider du backend) à
la place de « Source » ; le dialogue de modèle ne propose plus de réglage de
provider (le modèle reste lié à son backend) ; clés `models.models.form.*`
manquantes ajoutées (`identity`, `profile`, `cost`, `fetched`) — audit littéral
`t()`/`label()`/`topic=` désormais **0 clé absente** ; page Rôles : bouton
**Enregistrer** explicite (variant primaire) qui déclenche l'aperçu d'impact
puis la confirmation — la clé `models.roles.impact_button` (« Prévisualiser
l'impact ») est supprimée.

## 16. Suppression d'un modèle assigné : avertissement, pas refus ?

Révision de **D-M19** (26/10) : supprimer un modèle encore affecté à des rôles
est **autorisé**, avec avertissement partout — jamais de retrait silencieux.

- [x] `DELETE /api/llm/backends/{id}/models/{model}` : 200 avec
      `{model_name, used_by_roles}` (rôles encore affectés, triés) au lieu du
      409 ; l'**affectation est conservée** (`_role_config` tolère un modèle
      absent : la configuration du modèle disparaît, pas l'appel) ; le journal
      d'audit porte `used_by_roles` ; 404 si modèle inconnu
- [x] Page Modèles : le dialogue de confirmation liste les rôles concernés
      (avertissement, suppression possible) ; non assigné = message simple ;
      suppression = rafraîchissement du catalogue et de la page Rôles
- [x] Le refus 409 reste valable pour la suppression d'un **backend** utilisé
      (inchangé)
- [x] Tests : `test_delete_model_allowed_when_assigned` (config_store),
      scénario assigné/réaffecté dans `test_backend_name_conflict_and_used_deletion`

## 19. Suppressions : les affectations meurent avec leur modèle / backend ?

Révision de **§16** (26/10, retour opérateur) : des affectations conservées
après la suppression de leur modèle devenaient des **assignations fantômes**
qui bloquaient la suppression du backend (« encore affecté aux rôles » alors
qu'aucun modèle ne restait).

- [x] **Suppression d'un modèle** : les affectations des rôles concernés sont
      **retirées avec lui** — le rôle redevient « à assigner » (visible, D-M29) ;
      réponse `{model_name, unassigned_roles}` (ex-`used_by_roles`), audit
      identique ; la suppression reste autorisée avec avertissement
- [x] **Suppression d'un backend** : la garde porte sur les **modèles**
      enregistrés (409 listant les modèles), plus sur les rôles ; sans modèle,
      le backend part et les affectations orphelines (modèle jamais enregistré)
      sont retirées avec lui (contrainte FK `llm_roles.backend_id`, suppression
      immédiate avant le backend)
- [x] Tests : `test_delete_model_allowed_when_assigned`,
      `test_delete_backend_refused_while_models_remain`,
      `test_delete_backend_clears_orphan_role_assignments` ; scénario web complet
      dans `test_backend_name_conflict_and_used_deletion`

## 20. Édition de backend, garde sur les modèles ajoutés, credentials ?

- [x] **Édition d'un backend** (clé API comprise) : bouton **Modifier** par
      ligne ? le formulaire sert à l'ajout et à l'édition (`PATCH`) ; clé API et
      en-têtes **jamais réaffichés** (D-M11) — un champ vide conserve la valeur
      courante ; bouton Annuler, titre « Modifier le backend »
- [x] **Suppression d'un backend** : la garde porte sur les modèles **ajoutés**
      (`active`) — les centaines de candidats d'un relevé fournisseur
      n'annoncent plus « 465 modèle(s) » et **meurent avec le backend** (cache
      de relevé, FK `llm_models.backend_id`) ; message « modèle(s) ajouté(s) »
- [x] **Credentials des appels** (vérification demandée) : les appels portent la
      **clé API du backend** (`connection_for` déchiffre `api_key_enc` ?
      `params["api_key"]` — prouvé sur le fil par les sondes) ; la clé
      maîtresse `FACTORY_SECRET_KEY` ne sert qu'au chiffrement Fernet
      (`factory.llm.secrets`) et ne sort jamais de ce module — piné par
      `test_sdk_params_carry_provider_base_key_and_headers`
- [x] Tests : `test_delete_backend_purges_catalog_candidates` ; i18n
      (`edit_title`/`edit_keep`) + tsc + build + audit verts

## 17. Routage SDK des identifiants hors provider ?

Correctif (26/10, trouvé en test réel) : tout appel passait le nom de modèle
**nu** au SDK — LiteLLM tente alors d'en déduire le provider, lève
« LLM Provider NOT provided » avant d'appeler pour un identifiant qu'il ne
connaît pas (`xiaomi/mimo-v2.6-flash`), et routerait un nom à préfixe connu
(`anthropic/claude-…`) vers le provider natif au lieu de notre passerelle.

- [x] `client._wire_model` : les appels partent avec le préfixe `openai/` —
      la voie OpenAI-compatible de nos backends (`base_url`, D-M5) ; le SDK
      retire exactement ce préfixe, l'identifiant enregistré arrive **tel quel**
      côté endpoint (segment initial compris : `openai/gpt-4o` reste
      `openai/gpt-4o` sur le fil). Point d'étranglement unique
      (`_send_request`) : chat **et** Responses, coût et journalisation
      restent sur le nom enregistré
- [x] Tests : `test_sdk_model_keeps_unknown_provider_ids_verbatim` +
      `test_wire_model_resolves_in_the_pinned_sdk` (contrat avec le SDK épinglé :
      résolution `openai` + identifiant verbatim)

## 18. Frontière SDK : auth diagnostiquée, leviers et tools réparés ?

Investigation (26/10, « Missing Authentication header ») : sondes locales
serveur-mock — les deux voies SDK (`acompletion` **et** `aresponses`) envoient
bord à bord l'en-tête `Authorization` dès qu'une clé est configurée ; la chaîne
de persistance des clés est saine. Trois défauts réels corrigés, et le refus
d'auth dit désormais **ce qui partait** (cause réelle : `extra_headers` porte
un `Authorization` qui écrase la clé API — reproduit à l'identique).

- [x] **Diagnostic d'auth** : un 401 / refus de credentials devient
      « authentification refusée — clé API envoyée (empreinte `sk-…`) / aucune
      clé configurée / en-tête `Authorization` personnalisé présent (il remplace
      la clé API) », backend nommé ; la clé ne fuit jamais (D-M11)
- [x] **`extra_headers` sans valeur refusés** (config) : `Authorization: ` vide
      écrasait silencieusement la clé API et la requête partait non authentifiée
- [x] **Levier `thinking` (kill-switch / budget, D-M21)** : le provider openai
      du SDK refuse ce paramètre (`UnsupportedParamsError`) — il part
      **tel quel** via `extra_body` dans le corps de requête (annexe 1c)
- [x] **Pont MCP du SDK** : dès qu'il voit des `tools`, le SDK importe son pont
      MCP (dépendance `mcp` absente ? tout appel `tool_call` cassé) —
      `_skip_mcp_handler` désactive ce pont (jamais d'outils MCP ici)
- [x] Tests : `test_auth_report_names_the_credentials_sent`,
      `test_auth_failure_surfaces_the_credentials_report`,
      `test_backend_headers_refuse_empty_values`, leviers en `extra_body`

## 14. Correctif du 26/10 — modèles ajoutés vs candidats de catalogue ?

Décision : un modèle n'entre dans l'instance — et dans le sélecteur de la page
Rôles — que par un **choix explicite** de l'admin. Le relevé de catalogue
(`POST …/models/refresh`) n'importe plus tout le backend : il enregistre les
modèles du fournisseur comme **candidats inactifs** (`llm_models.active`,
migration `0018`) qui nourrissent l'écran « Modèles » ; l'ajout se fait bouton
par bouton (« Ajouter ») ou par saisie manuelle.

- [x] Colonne `llm_models.active` (migration `0018`) : ajout via l'API = actif,
      candidat de relevé = inactif ; historique : les saisies manuelles
      (`source = 'manual'`) restent actives, les imports de masse (`'provider'`)
      deviennent des candidats
- [x] `GET /api/llm/catalog` (sélecteur Rôles) ne renvoie que les modèles
      **ajoutés** — un modèle jamais ajouté n'est jamais listé ; le rafraîchissement
      ne bump plus la `config_version` (découvrir un candidat n'est pas un
      changement de configuration)
- [x] Page Modèles : **« Modèles ajoutés » en premier** (boutons Modifier /
      Supprimer par ligne, comme la page Backends), puis « Catalogue du
      fournisseur » (candidats, bouton **Ajouter**, filtre, relevé), puis le
      formulaire d'ajout/édition
- [x] Tests : `test_backend_test_and_model_refresh` (candidats inactifs +
      activation) et `test_model_active_marks_instance_membership` ;
      `i18n:check` + build webui verts
