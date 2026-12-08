# Plan — Migration de la configuration LLM vers LiteLLM SDK

Document de proposition · **24 octobre 2026** · Statut : **proposé** (revu les 23–24/10 · revue complémentaire du 24/10 intégrée · **amendé le 25/10** : suppression totale de `models.yaml`, D-M29 · **amendé le 25/10 (2)** : UX des backends par presets, D-M30)
Références : `AGENTS.md` (invariants), `docs/architecture.md` §12–13, `docs/rapport.md`,
`docs/plan-webui.md`, `docs/rapport-ui.md`, `docs/CHECKLIST.md`, `models.yaml` (version 8).
Suivi d'avancement : fondu dans `docs/CHECKLIST.md` §9 (la checklist dédiée a été supprimée le 27/10).

> Ce plan **remplace** la position actée le 22/10 (« édition de la conf depuis l'UI —
> non retenu », `docs/CHECKLIST.md` §7/§9 et `docs/rapport.md` §8). Le périmètre est plus
> large qu'une UI : c'est une **migration de la couche LLM vers l'écosystème
> LiteLLM SDK** (registre de providers, catalogue de modèles, chemin d'appel), avec
> la configuration pilotée par la webui et des simplifications assumées décidées à
> la revue du 24/10 (§ annexe 1 : suppression du modèle de repli et de toute la
> stack de conflits de famille).

---

## 0. Demande (résumé, revue du 24/10 comprise)

1. Sortir la configuration des modèles des fichiers ; configuration **dans la
   webui**, en **partie admin**.
2. Espace admin en **trois écrans** : (1) **Backends** — ajouter des backends
   (intégrant LiteLLM : providers, listes de modèles, paramètres de thinking,
   coûts) ; (2) **Modèles** — ajouter/configurer autant de modèles que voulu par
   backend ; (3) **Rôles** — affecter un modèle à chaque rôle.
3. **Thinking** : une **carte-guide par rôle** explique les qualités attendues ;
   l'admin choisit le mode de thinking **parmi les options que le provider publie**
   pour le modèle. La responsabilité de la configuration est à l'admin.
4. **Conflits de famille** : plus aucune détection ni gestion — toute la stack
   actuelle est **supprimée** (annexe 1).
5. **Modèle de repli (`fallback`)** : fonctionnalité **supprimée** — on veut la
   certitude du modèle utilisé.
6. Protocoles : **OpenAI Compatible** et **OpenAI Responses**, via le SDK.
7. Spécification manuelle d'un modèle toujours possible.
8. Mise de côté de la CLI pour la configuration ; supprimer ce qui n'est plus
   utile (épinglage de version, restore de config).
9. **L'intégralité des settings de `.env` migre vers la partie admin de l'UI**,
   à l'exception de `FACTORY_DB_URL` (+ `FACTORY_SECRET_KEY`, exception signalée —
   §6.3).

Revue complémentaire du 24/10 — décisions d'exécution :

10. **Invalidation** : pas de mécanisme transitionnel — l'UI **marque
    visuellement** les étapes dont le corpus traduit est déprécié (badge « corpus
    déprécié ») et **invite** à relancer ; la relance reste **facultative**.
11. **Retries** : couche unique **applicative** (D-M25 revise) - le SDK est emis
    avec `num_retries=0`, chaque tentative franchit la porte de debit, et
    l'epuisement remonte en `LlmTransportError`.
12. **`app_settings` schéma-typé** : chaque réglage a un type, un défaut et des
    contraintes, validés à l'écriture (§6.3).
13. **Variables de connexion `.env` supprimées** : `FACTORY_LLM_BASE_URL`,
    `FACTORY_LLM_API_KEY`, `OPENAI_URL`, `OPENAI_APIKEY` ne sont lues qu'une fois
    par l'import (§8), puis retirées.
14. **Cartes-guide** : contenu proposé avec recommandations SOTA (annexe 2),
    révisable par l'opérateur.
15. **Pilote de coût sur 20 chapitres** (au lieu de 100).

Revue du 25/10 — **suppression totale de `models.yaml`** (D-M29, abroge D-M2) :

16. **`models.yaml` supprimé entièrement** : le fichier, le repli de démarrage
    (ex-§8.6) **et** l'import (ex-§8, `POST /api/llm/import`, écran d'import)
    disparaissent. Backends, modèles et rôles se configurent **uniquement** par
    la webui (écran « Modèles ») ; la base est la seule source de config, sans
    repli ni second chemin de saisie.
17. **Pas de mécanisme de migration** : la configuration se saisit dans la webui
    (Backends → Modèles → Rôles) ; `GET /api/llm/export` (JSON sans secret)
    reste la seule sauvegarde. Un rôle non assigné échoue à l'appel avec un
    message explicite (« assignez un modèle dans la webui ») — plus de config
    servie par un fichier.

---

## 1. Analyse de la proposition

### 1.1 Ce qui existe déjà

| Brique | Emplacement | Sort dans la migration |
|---|---|---|
| Modèle de rôle | `llm/roles.py` (`RoleConfig`, `ModelsConfig`) | conservé, **moins** `fallback` |
| Identifiant effectif (`spec`) | `RoleConfig.spec` | conservé, gagne `backend:<id>` (D-M8) |
| Tarifs | `ModelPrice`, `estimate_cost()` | **supprimés** — coût natif du SDK ; modèle hors carte / local = **0 $** (D-M22) |
| Conflits de famille | `family_conflicts`, `_model_family`, `_same_family`, `_same_model_name`, `_VENDOR_PREFIXES`, `_validate_second_chance` | **SUPPRIMÉS** (annexe 1) |
| Modèle de repli | `RoleConfig.fallback`, `gateway.py:778-779` (`models_to_try`), batch, manifeste | **SUPPRIMÉ** (annexe 1) |
| Escalade de raisonnement | `escalate_effort()`, `effort_ladder` (`roles.py:173`) | **conservé** (§7, encadré « escalade ») |
| Passerelle HTTP `httpx` | `llm/gateway.py` | **remplacée** par le SDK LiteLLM (D-M5) |
| Params de thinking maison | `gateway.reasoning_params` (double vocabulaire `metadata.enable_thinking` + `reasoning`), `_WIRE_EFFORTS*` | **SUPPRIMÉS** — compatibilité gérée nativement par le SDK (D-M21) |
| Journal de provenance | table `llm_calls` | conservé, gagne `backend_id` |
| Manifeste de run | `runs.models` (`prepass/pipeline.py`) | conservé, enrichi (backend, `config_version`) |
| API web existante | `web/routers/llm.py` (`/api/llm/config`, `/api/llm/test`) | étendue, devient l'API de configuration |
| Affichage webui | `AuditPage` (`LlmConfigCard`) | résumé + lien vers l'espace admin |

### 1.2 L'écart exact

La configuration est **répliquée à trois endroits** et lue par **16 sites** :

| Emplacement | Contenu | Problème |
|---|---|---|
| `models.yaml` (version 8) | 9 rôles, 5 prix, ~100 lignes de commentaires | modèles listés à la main ; disparition d'un modèle = découverte par l'échec |
| `.env` `FACTORY_LLM_BASE_URL` / `FACTORY_LLM_API_KEY` | **un seul** backend, une seule clé | multi-backend impossible ; secret dans un fichier texte |
| `.env` `OPENAI_URL` / `OPENAI_APIKEY` / `OPENAI_MODEL` | surcouche dev/test | un seul modèle pour tous les rôles |

Les 16 lectures : `cli.py` (168, 504), `bible/inherit.py` (795), `temporal/app.py`
(57), `web/routers/bible.py` (75), `orchestration/stages.py` (185, 228, 620, 741),
`orchestration/manager.py` (441), `web/routers/llm.py` (37, 71),
`web/routers/review.py` (780, 900, 944), `web/routers/system.py` (56).

La passerelle porte **un seul** `base_url` + **une seule** `api_key`
(`gateway.py:513-514`) : le multi-backend exige de faire descendre l'endpoint
jusqu'au rôle — c'est précisément ce que le SDK LiteLLM fait déjà (chaque appel
porte son provider, son `api_base`, sa clé, son modèle).

### 1.3 Points de tension avec les invariants

| Invariant | Tension | Arbitrage |
|---|---|---|
| **1 — IDs stables, jamais de texte brut** | une clé d'API est un secret | secrets chiffrés (§4) ; les ids de modèle restent des chaînes fournisseur mais ne servent jamais de clé de cache |
| **5 — juge d'une autre famille** | plus aucune détection ni blocage | **invariant porté par l'admin** : la carte-guide du rôle `judge` le rappelle (méthode), la responsabilité est assumée et tracée (D-M9) — à refléter dans `AGENTS.md` |
| **6 — invalidation comme dans un build** | le `spec` ne contient que le modèle | le `spec` gagne `backend:<id>` (D-M8) ; pas d'épinglage de version : une nouvelle version de modèle = un modèle différent = `spec` différente (D-M18) |
| **9 — provenance complète** | le manifeste ne dit pas quel endpoint a servi | manifeste enrichi (`backend`, `config_version`) + `llm_calls.backend_id` |
| **AGENTS.md « aucun hébergement LLM »** | inchangé | on décrit des endpoints distants |

### 1.4 Verdict

Faisable, avec trois renforcements issus de la revue du 24/10 :

1. **la base est la seule source de vérité** (la webui est l'unique éditeur) ;
2. **les secrets ne sortent jamais du serveur** ;
3. **la simplification par suppression** : fallback et conflits de famille
   disparaissent (annexe 1) — moins de code maison, moins d'ambiguïté sur le
   modèle effectivement utilisé.

---

## 2. Décisions

| # | Décision | Arbitrage et justification |
|---|---|---|
| **D-M1** | La configuration LLM vit **en base** ; la webui est son seul éditeur | une source de vérité, versionnée, auditée, cohérente entre webui, worker Temporal et CLI |
| **D-M2** | *(abrogé par D-M29)* `models.yaml` devait rester lisible en import et exportable en JSON, sans lecture à l'exécution | — |
| **D-M3** | Clé API **chiffrée au repos** (Fernet, `cryptography`), clé maîtresse dans `FACTORY_SECRET_KEY` (hors dépôt) | pas de secret en clair en base, ni dans les logs, ni dans les sauvegardes |
| **D-M4** | La version de configuration est un **compteur applicatif** jamais dérivé du chiffre | rotation de clé sans invalidation de traduction |
| **D-M5** | **Adoption maximale du SDK LiteLLM** : tout ce que le SDK gère nativement est **délégué au SDK** — transport chat/responses, retries, timeouts, mapping d'erreurs, usage, coût, registry et listing de modèles. Notre couche ne garde que ce que le SDK ignore : config des rôles, `spec`/clés d'idempotence, enrichissement `llm_calls` (callbacks SDK), plafond de budget, enveloppe `output_mode`, artefacts, manifeste | maintenabilité : la plomberie multi-provider et les protocoles vivent dans le SDK ; les invariants du projet (idempotence, provenance, coût borné) restent les nôtres |
| **D-M6** | **LiteLLM = registre de providers et de métadonnées** : presets de backends, listes de modèles, paramètres de thinking publiés (`supported_openai_params`), coûts (`model_cost`) | les « propositions remontées par le provider » viennent du registre ; l'admin choisit |
| **D-M7** | Le **mode de thinking est choisi par l'admin** parmi les **options que le provider publie** pour le modèle — guidé par la carte-guide du rôle, jamais dérivé automatiquement | le guide explique les qualités attendues, l'admin arbitre et en est responsable |
| **D-M8** | Le `spec` d'un rôle gagne `backend:<id>` (**id stable**, jamais le nom affiché ni l'`api_base`) | deux backends servant le même nom de modèle sont deux requêtes différentes (invariant 6) ; renommer un backend n'invalide rien |
| **D-M9** | **Plus aucune détection ni gestion des conflits de famille** : la stack (`family_conflicts`, `FamilyConflict`, `_model_family`, `_same_family`, `_same_model_name`, `_normalized_model_name`, `_second_chance_family`, `_VENDOR_PREFIXES`, `_validate_second_chance`) est **supprimée** (annexe 1) | la responsabilité incombe à l'admin (D-M7) ; la carte-guide du rôle `judge` porte le rappel méthodologique (invariant 5), sans code |
| **D-M10** | Tout l'espace de configuration (backends, modèles, rôles) est **réservé à `admin`** ; `editor`+ garde la lecture et les tests ; **aperçu d'invalidation** avant enregistrement d'un changement de rôle | partie admin ; changer le modèle du traducteur est un acte lourd → confirmation |
| **D-M11** | L'API ne renvoie **jamais** de clé : `key_set: bool` + indice (`…abcd`) ; jamais journalisée (`llm_calls`, `audit_log`, logs) | le secret ne sort jamais du serveur |
| **D-M12** | Chaque run **épingle** la `config_version` qu'il utilise ; l'UI alerte si un rôle a changé depuis le début du run | déjà demandé par la checklist (« modèle épinglé dans le manifeste, alerte sur changement en cours de run ») |
| **D-M13** | Le mode dev/test (surcharge d'un seul modèle pour tous les rôles) est **conservé mais devient un réglage admin** (`app_settings.dev_override_model`), avec bandeau « mode dev/test » | ne pas casser la boucle de dev/tests ; la surcharge quitte `.env` (D-M23) |
| **D-M14** | L'espace admin est en **trois écrans en cascade** : Backends → Modèles → Rôles ; chaque écran ne dépend que du précédent | la page « Rôles » ne choisit que parmi des objets déjà validés |
| **D-M15** | Une **carte-guide par rôle** décrit les qualités attendues (fiabilité de la sortie structurée, raisonnement, long contexte, coût) et le thinking typique ; c'est de l'information, pas un filtre (annexe 2) | l'admin choisit en connaissance de cause ; contenu **proposé** (annexe 2, recommandations SOTA), révisable par l'opérateur |
| **D-M16** | Le profil de thinking d'un modèle reprend la forme `reasoning_options` (`{"type":"effort","values":[…]}`, `{"type":"toggle"}`, `{"type":"budget_tokens"}`) ; `RoleConfig` gagne `reasoning_budget: int\|None` | couvre effort / toggle / budget sans vocabulaire maison ; valeurs acceptées = celles que le provider publie |
| **D-M17** | **Le modèle de repli (`fallback`) est supprimé** (annexe 1) : on veut la certitude du modèle utilisé ; un échec reste un échec | retries (natifs du SDK) mais **jamais** de bascule de modèle ; la provenance dit toujours exactement quel modèle a produit quoi |
| **D-M18** | **Pas d'épinglage de version de modèle** : une nouvelle version = un modèle différent (nouvel id fournisseur) = `spec` différente = invalidation correcte | pas de mécanisme de version à gérer ; la sémantique existante suffit |
| **D-M19** | Renommage des backends **autorisé** (l'id stable porte le `spec`) ; suppression d'un modèle = **autorisée avec avertissement**, les affectations des rôles concernés sont **retirées avec lui** (révision du 26/10 : réponse `unassigned_roles`, journal — le rôle redevient « à assigner ») ; suppression d'un backend = refusée (409) **tant que des modèles ajoutés y sont enregistrés** (les candidats de catalogue partent avec lui, cache de relevé) et les affectations orphelines partent aussi ; l'historique de configuration est **consultable, sans restore** | pas de restore : la base est la vérité courante, l'historique sert à l'audit ; jamais d'affectation fantôme pointant vers du vide |
| **D-M20** | Escalade (`effort_ladder`) : conservée **uniquement pour les profils à efforts** ; un modèle `toggle` ou `budget` n'escalade pas (budget fixé par l'admin) | une seule mécanique d'escalade = simple et robuste ; une échelle « budget » parallèle n'est pas justifiée aujourd'hui |
| **D-M21** | **Params de thinking maison supprimés** (double vocabulaire, `_WIRE_EFFORTS*`) : la compatibilité multi-modèles est **nativement gérée par le SDK**. Pour un modèle local ou un cas spécifique, l'admin ajoute lui-même les **en-têtes** (clé/valeur) du backend — la configuration propre à chaque modèle est de sa responsabilité | plus de workaround de compatibilité dans le code ; le SDK mappe les leviers (`reasoning_effort`, `thinking`, budget) vers chaque provider — **révision 01/11/2026** : prémisse fausse pour le kill-switch `thinking: false` sur OpenRouter (ignoré, la pensée tourne et le raisonnement est facturé — sonde mesurée : 12 tokens de raisonnement pour 3 tokens de sortie) ; le **transport** mappe désormais ce kill-switch vers le levier natif du endpoint `reasoning: {"enabled": false}` (0 token mesuré) — mapping provider ciblé du levier SDK, hors dialecte applicatif |
| **D-M22** | **Pas de surcharge de prix** : le coût vient de la carte du SDK ; un modèle hors carte ou local est compté à **0 $** | coût des modèles locaux assumé à 0 ; pas de colonne de prix à maintenir ; le budget reste borné sur le coût réellement facturé |
| **D-M23** | **Tous les settings de `.env` migrent vers la partie admin** (table `app_settings`), sauf `FACTORY_DB_URL` (exception demandée) et `FACTORY_SECRET_KEY` (**exception signalée** : la clé de chiffrement ne peut pas vivre dans la base qu'elle protège) | une seule surface de configuration ; `.env` se réduit à deux variables |
| **D-M24** | **Pas de mécanisme transitionnel à l'invalidation** : les étapes dont le corpus traduit est déprécié sont **marquées visuellement** (badge « corpus déprécié » + volume de segments) et **invitées** à relancer ; la relance reste **facultative** (jamais automatique) | on n'interrompt pas la continuité : le marquage informe, l'utilisateur arbitre le rythme et le coût du re-traitement |
| **D-M25** | **Retries applicatifs, couche unique** (revision du 05/12/2026) : le SDK est emis avec `num_retries=0` ; la passerelle rejoue les pannes transitoires (408/409/425/429/5xx, connexion, timeout) et chaque tentative franchit la porte de debit. Reglages `llm_max_attempts` (1..15, defaut 3), `llm_retry_base_delay_s` (defaut 1 s), `llm_retry_max_delay_s` (defaut 30 s) reintroduits en `app_settings` ; `Retry-After` honore. L'epuisement remonte en `LlmTransportError`, jamais en `LlmResponseError` | une seule couche de retry, chaque emission gatee ; pas d'interaction ambigue avec la reprise Temporal |
| **D-M26** | **`app_settings` est schéma-typé** : registre `SETTING_SCHEMAS` (clé → type, défaut, contraintes) ; validation à l'écriture (400 sur violation), lecture typée | pas de valeur opaque : une erreur de saisie est refusée à l'enregistrement, jamais découverte à l'exécution |
| **D-M27** | **Les variables de connexion `.env` sont supprimées** (`FACTORY_LLM_BASE_URL`, `FACTORY_LLM_API_KEY`, `OPENAI_URL`, `OPENAI_APIKEY`) : lues une seule fois par l'import (§8), puis retirées | la connexion vit dans `llm_backends` (multi-backend) ; aucun endpoint ni secret en `.env` |
| **D-M28** | **Pilote de coût sur 20 chapitres** (au lieu de 100), `bench --witness`, tarifs réels | extrapolation tarifaire suffisante à coût maîtrisé ; la montée en charge reste conditionnée par les jalons du projet |
| **D-M29** | **`models.yaml` supprimé entièrement** (fichier, repli de démarrage, import YAML et son écran/API) : backends, modèles et rôles se configurent **uniquement** par la webui ; la base est la seule source, sans repli fichier — un rôle non assigné échoue à l'appel avec un message explicite | revue du 25/10 : conserver le fichier (D-M2) entretenait une seconde source de configuration et un chemin d'entrée parallèle ; l'export JSON sans secret (§6.4) reste la seule sauvegarde, la doctrine « pas de restore » (D-M19) s'applique telle quelle |
| **D-M30** | **L'écran « Backends » propose les backends connus du SDK LiteLLM** (registre curé : provider, endpoint, protocole pré-remplis et verrouillés) ; la **configuration custom** (adresse libre, protocole, en-têtes, clé provider) n'est ouverte que sur l'entrée **« OpenAI Compatible »**. Les presets auto-hébergés (Ollama, vLLM, LM Studio) gardent leur adresse de service éditable — c'est un paramètre de déploiement, comme la clé API | l'admin ne saisit plus de provider/protocole/adresse à la main pour un backend connu ; le choix du type fait la configuration ; le type custom garde la porte ouverte aux cas spécifiques |

---

## 3. Modèle de données

### 3.1 Tables nouvelles (migration `0015`)

```python
class LlmBackend(Base):
    """Un backend LLM (provider + adresse + secret)."""

    __tablename__ = "llm_backends"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)   # "bk_" + 12 hex — id stable, dans le `spec`
    name: Mapped[str] = mapped_column(String(120), unique=True)     # affiché, renommable (D-M19)
    provider: Mapped[str] = mapped_column(String(64))               # clé registre LiteLLM (ex. "openrouter", "openai", "ollama")
    base_url: Mapped[str] = mapped_column(String(512))
    protocol: Mapped[str] = mapped_column(String(32))               # openai_chat | openai_responses
    api_key_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    key_hint: Mapped[str | None] = mapped_column(String(8), nullable=True)      # "…abcd"
    key_cipher_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    extra_headers: Mapped[dict[str, Any] | None] = mapped_column(JsonType)   # clé/valeur, saisies par l'admin (cas spécifiques, modèles locaux — D-M21)
    timeout_s: Mapped[float] = mapped_column(Float, default=600.0)
    max_concurrency: Mapped[int] = mapped_column(Integer, default=0)  # 0 = illimité
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LlmModel(Base):
    """Modèle enregistré sur un backend (choisi et configuré par l'admin)."""

    __tablename__ = "llm_models"
    __table_args__ = (UniqueConstraint("backend_id", "model_name", name="uq_llm_models_backend_model"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    backend_id: Mapped[str] = mapped_column(ForeignKey("llm_backends.id", ondelete="CASCADE"), index=True)
    model_name: Mapped[str] = mapped_column(String(256))     # id fournisseur (litellm "model")
    source: Mapped[str] = mapped_column(String(16))          # provider | manual | catalog
    context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Pas de colonne de prix (D-M22) : coût = carte du SDK (`model_cost`),
    # affiché en info ; hors carte / local = 0 $.
    supports_structured_output: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Profil de thinking (D-M16), forme `reasoning_options` :
    reasoning_options: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    # Choix de l'admin (D-M7) — le mode de thinking actif pour ce modèle :
    thinking: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reasoning_effort: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reasoning_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LlmRole(Base):
    """Affectation d'un modèle à un rôle."""

    __tablename__ = "llm_roles"

    role: Mapped[str] = mapped_column(String(32), primary_key=True)
    backend_id: Mapped[str] = mapped_column(ForeignKey("llm_backends.id"), index=True)
    model: Mapped[str] = mapped_column(String(256))
    max_token: Mapped[int | None] = mapped_column(Integer, nullable=True)
    effort_ladder: Mapped[list[str] | None] = mapped_column(JsonType)   # escalade (§7)
    output_mode: Mapped[str] = mapped_column(String(16), default="tool_call")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class AppSetting(Base):
    """Settings d'application (ex-`.env`, D-M23)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)   # ex. "budget_usd", "judge_passes"
    value: Mapped[Any] = mapped_column(JsonType)                     # typé selon `SETTING_SCHEMAS` (§6.3, D-M26)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LlmConfigVersion(Base):
    """Journal de configuration : audit + épinglage de run (D-M12). Pas de restore (D-M19)."""

    __tablename__ = "llm_config_versions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JsonType)   # config effective (sans secret)
    changed_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
```

Le thinking vit sur le **modèle** (choix de l'admin parmi les options du
provider, D-M7) et non sur le rôle : deux rôles partageant le modèle partagent le
même mode, ce qui garantit que ce que l'admin a choisi est ce qui part dans la
requête. Le rôle n'en reste pas moins la clé de résolution (`role → modèle`).

### 3.2 Modifications existantes (migration `0016`)

- `llm_calls.backend_id : str | None` (indexé) — provenance : quel backend a servi.
- `runs.models` (manifeste) : `{role: {backend, backend_id, model, thinking,
  reasoning_effort, reasoning_budget, max_token, output_mode}}` + `runs.config_version`.
  Les anciens manifestes (avec `fallback`) restent lisibles par la page
  Provenance (les deux formes sont affichées).
- **Supprimé** : `fallback` partout (champs de rôles, `gateway.models_to_try`,
  batch, `schemas.RoleConfigOut.fallback`, manifeste) — annexe 1.

### 3.3 Le service de configuration

Nouveau module `src/factory/llm/config_store.py` :

```python
async def load_models_config(session) -> ModelsConfig          # rôles depuis la base
async def save_role(session, role, payload, user_id) -> ModelsConfig
async def effective_models(session) -> ModelsConfig
```

`ModelsConfig` reste la structure en mémoire ; `RoleConfig` perd `fallback` et
gagne `backend_id` ; pas de carte de prix (D-M22 : coût = carte du SDK). Le `spec` :

```
<backend_id>:<model>|thinking:on|effort:high|max_token:4096|output:json_schema
```

`effort_ladder` reste exclu du `spec` (il pilote l'escalade, pas la requête de
base) ; l'escalade produit une variante dont le `spec` porte l'effort escaladé
(déjà le cas aujourd'hui, invariant 6).

### 3.4 Conséquence : invalidation de masse à la bascule

Ajouter `backend:` au `spec` change la clé de tous les segments traduits. C'est le
comportement correct (invariant 6) ; la bascule est **annoncée** et l'UI affiche le
rayon d'impact avant enregistrement (§7.4). *(L'ancien scénario « un seul backend
importé » a disparu avec l'import — D-M29.)*

**Pas de mécanisme transitionnel (D-M24)** : la dépréciation est **visuelle et
facultative**. Les étapes dont le corpus traduit est déprécié (clé de cache
changée) portent un **badge « corpus déprécié »** dans la vue pipeline, avec le
volume de segments concernés et une invitation à relancer l'étape. La relance
n'est **jamais automatique** : l'utilisateur décide du rythme et du coût du
re-traitement ; rien n'est effacé, l'ancien corpus reste consultable jusqu'au
re-traitement effectif.

---

## 4. Secrets : stockage des clés API

1. **Jamais en clair** : ni en base, ni dans les logs, ni dans `audit_log`, ni dans
   `llm_calls`, ni dans les sauvegardes.
2. **Chiffrement au repos** : `cryptography` (Fernet), clé maîtresse dans
   `FACTORY_SECRET_KEY` (hors dépôt).
3. **Pas de clé maîtresse ⇒ pas de clé stockée** : l'API refuse d'enregistrer une
   clé ; les backends sans authentification (inférence locale) restent utilisables.
4. **Rotation** : `key_cipher_id` identifie la clé maîtresse ayant chiffré chaque
   ligne ; `POST /api/llm/secrets/rotate` rechiffre tout. La rotation ne change pas
   la `config_version` (D-M4) : aucune traduction invalidée.
5. **Retour API minimal** : `key_set: true`, `key_hint: "…abcd"`. L'écriture d'une
   clé est « nouvelle valeur ou absent » : jamais de relecture.
6. Module `src/factory/llm/secrets.py` : `master_key()`, `encrypt()`,
   `decrypt()`, `hint()`.

| Endpoint | Réponse | Jamais |
|---|---|---|
| `GET /api/llm/backends` | `id, name, provider, protocol, base_url, key_set, key_hint, …` | `api_key` |
| `POST /api/llm/backends/{id}/test` | `{ok, latency_ms, models_listed, error}` | la clé, les en-têtes |

---

## 5. LiteLLM SDK : le chemin d'appel

### 5.1 Ce que le SDK prend en charge

| Besoin | Outil LiteLLM | Note |
|---|---|---|
| Appel chat | `litellm.acompletion(model=…, api_base=…, api_key=…)` | chaque appel porte son backend |
| Appel responses | `litellm.responses(…)` | OpenAI Responses sans adaptateur maison |
| Retries / timeouts / erreurs | politique applicative autour du SDK | retries **applicatifs uniquement** (D-M25 revise) : `num_retries=0`, chaque tentative gatee, backoff borne et `Retry-After` ; chaque tentative journalisee (§5.2) |
| Usage (tokens, cached, reasoning) | usage natif du SDK | notre parsing maison est **supprimé** |
| Coût de l'appel | `litellm.completion_cost` + `model_cost` | notre carte de prix maison est **supprimée** ; hors carte / local = 0 $ (D-M22) |
| Registre de providers | `litellm_provider`, presets | alimente l'écran « Backends » |
| Liste de modèles | registry + `litellm.model_cost` | alimente l'écran « Modèles » |
| Paramètres de thinking | `supported_openai_params`, `reasoning_effort` | alimente le choix de l'admin (D-M7) |
| Coûts / contexte | `model_cost` (4 261 entrées) | alimente la carte d'information modèle |
| Multi-providers | 100+ | OpenRouter, OpenAI, Ollama, vLLM, SGLang, DeepSeek, Mistral, Groq, Together, Azure, Bedrock, Vertex… |

### 5.2 Ce qui reste chez nous (le SDK ne touche pas)

- `RoleConfig` / `spec` / clés d'idempotence (`translation_key`, `repair_key`,
  `judge_key`, `scene_key`) ;
- journal `llm_calls` : **alimenté par les callbacks du SDK** (chaque tentative,
  y compris les retries), enrichi de nos champs (rôle, `spec`, `backend_id`,
  `prompt_version`, `bible_version`, `payload_ref`) ;
- **plafond de budget** (coût = carte du SDK ; hors carte / local = 0 $ — D-M22) ;
- enveloppe `output_mode` (`tool_call` / `json_schema` / `auto` avec repli) — le
  corps structuré est construit par nous, passé au SDK ;
- le choix de thinking de l'admin (`thinking` / `reasoning_effort` /
  `reasoning_budget`) passé tel quel aux params du SDK — **pas de dialecte
  maison** (D-M21) ;
- artefacts (`payload_ref`), manifeste de run + épinglage de `config_version` ;
- limiteur de concurrence par backend (simple sémaphore) et porte d'affinité par
  modèle : **conservés** — pas gérés nativement par le SDK (spécificités de notre
  chemin d'appel) ;
- voie batch : **SDK natif là où le provider la supporte** ; sinon pas de mode
  batch pour les modèles de ce provider (tranché, §14.2).

### 5.3 Thinking : ce que remonte le provider, ce que choisit l'admin

1. Le registre LiteLLM (+ `models.dev`, listing du fournisseur) publie, **par
   modèle**, les options de thinking (`reasoning_options`) : liste d'efforts
   (`minimal/low/medium/high/xhigh/max`…), ou `toggle` seul, ou `budget_tokens`
   (avec bornes).
2. L'écran « Modèles » affiche ces options ; l'admin **choisit** le mode actif du
   modèle (pensée on/off, effort, budget) — D-M7.
3. La carte-guide du rôle (annexe 2) explique les qualités attendues pour
   orienter ce choix ; la responsabilité est à l'admin (D-M9).
4. Le SDK **mappe nativement** les leviers vers chaque provider (D-M21) — plus de
   dialecte maison. Les cas spécifiques (modèles locaux, en-têtes attendus par un
   backend) relèvent des **en-têtes ajoutés par l'admin** (`extra_headers`,
   clé/valeur) : la configuration propre à chaque modèle est sa responsabilité.

### 5.4 Escalade de raisonnement (ce que c'est)

`effort_ladder` + `escalate_effort()` (`roles.py:173`) : quand une fenêtre de
traduction est signalée **difficile** (signal C2.2 ou risque de scène), l'effort de
raisonnement du traducteur est **escaladé** le long d'une échelle ordonnée
(défaut `low → mid → high → xhigh`), en visant l'avant-dernier palier puis le
dernier. Objectif : dépenser plus de raisonnement **uniquement** sur les passages
durs, sans relever l'effort partout (coût). L'escalade ne s'applique qu'au rôle
`translator` ; la variante escaladée porte son propre `spec` (donc sa propre clé
d'idempotence, invariant 6).

Nouvelle règle avec les profils `reasoning_options` (D-M16) — **décision D-M20** :
l'escalade ne concerne que les profils **à efforts** ; l'échelle `effort_ladder`
est filtrée sur les paliers publiés par le modèle. Un profil `toggle` ou
`budget_tokens` **n'escalade pas** (le budget est fixé par l'admin) : une seule
mécanique d'escalade, sans échelle parallèle. Une escalade de budget n'est pas
justifiée aujourd'hui ; elle resterait une extension possible si le besoin se
manifeste.

| Profil du modèle | Escalade |
|---|---|
| `effort` (liste de paliers) | échelle `effort_ladder` parmi les paliers publiés |
| `budget_tokens` | **aucune** (budget fixé par l'admin) |
| `toggle` | **aucune** (rien à graduer) |

### 5.5 Pour / contre de l'intégration du SDK LiteLLM

| | Pour | Contre |
|---|---|---|
| Providers | 100+ providers ; ajouter un provider = configuration, pas du code | dépendance lourde (openai, tiktoken, …) : arbre transitif, install et import plus lents |
| Protocoles | `acompletion` **et** `responses` sans adaptateur maison | le mapping de nos params vers les siens peut différer silencieusement d'une version à l'autre |
| Métadonnées | `model_cost`, `supported_openai_params`, contextes : exactement ce que l'UI demande | carte maintenue par la communauté : à croiser avec `models.dev` |
| Comportement | retries, timeouts, mapping d'erreurs maintenus en amont | opacité : retries internes qui doublonnent les nôtres, exceptions à reclassifier |
| Code | suppression de ~1 600 lignes de transport (`gateway.py`, `batch.py`) | réécriture des tests à la frontière SDK (`test_gateway.py`, ~1 200 lignes) |
| Provenance | — | dérive SDK : une montée de version peut altérer les requêtes sans changer le `spec` |
| Fournisseurs non-OpenAI | Bedrock, Vertex, Gemini natifs « gratuitement » | nouveaux cas à tester si on les active |

**Décision du 24/10 : adoption maximale du SDK** — tout ce que le SDK gère
nativement est délégué (D-M5). La table ci-dessus sert de mémoire des arbitrages ;
l'alternative « `httpx` maison » est **écartée** (son intérêt — maîtrise du corps
de requête — est couvert par les tests de contrat à la frontière SDK).

Garde-fous d'une adoption maximale :

1. `litellm` n'est importé que par `client.py` (isolation de la dépendance) ;
2. **journalisation de chaque tentative via les callbacks du SDK** : les retries
   du SDK sont adoptés, chaque tentative (échec compris) remonte dans `llm_calls`
   pour que le budget et la provenance restent exacts — **support natif du SDK,
   assumé** ;
3. la **version du SDK est épinglée (`litellm==0.106.3`) et enregistrée dans le
   manifeste** (`runs.config`) : la dérive d'une montée de version devient visible
   en provenance ;
4. tests de contrat à la frontière SDK + jeu de comparaison avant/après à la
   bascule (M5) : les requêtes produites doivent être identiques à celles du
   client `httpx` sur le corpus de test.

---

## 6. API HTTP

Routage sous `/api/llm` ; écriture réservée à `admin` (D-M10), tests à `editor`+,
lecture à `reader`.

### 6.1 Backends

| Méthode | Chemin | Description |
|---|---|---|
| `GET` | `/api/llm/provider-presets` | backends connus proposés à l'écran « Backends » (D-M30) |
| `GET` | `/api/llm/backends` | liste (jamais de clé) |
| `POST` | `/api/llm/backends` | création (`name`, `provider`, `protocol`, `base_url`, `api_key`?, …) |
| `PATCH` | `/api/llm/backends/{id}` | modification, **renommage autorisé** (D-M19) |
| `DELETE` | `/api/llm/backends/{id}` | **refusée** tant que des **modèles ajoutés** y sont enregistrés (409, liste explicite) ; les candidats de catalogue et les affectations de rôles orphelines sont retirés avec le backend (révision D-M19, 26/10) |
| `POST` | `/api/llm/backends/{id}/test` | test de connectivité + capabilities (journalisé) |
| `GET` | `/api/llm/backends/{id}/models` | modèles enregistrés + cache |
| `POST` | `/api/llm/backends/{id}/models/refresh` | interroge le registre/fournisseur |
| `POST` | `/api/llm/backends/{id}/models` | **ajout manuel** d'un modèle |
| `DELETE` | `/api/llm/backends/{id}/models/{model_name}` | **autorisée même affectée à des rôles** — avertissement : réponse `{model_name, unassigned_roles}` (affectations **retirées** avec le modèle, rôle « à assigner »), 404 si modèle inconnu (révision D-M19, 26/10) |

### 6.2 Rôles

| Méthode | Chemin | Description |
|---|---|---|
| `GET` | `/api/llm/roles` | rôles + affectation + `spec` + carte-guide |
| `PUT` | `/api/llm/roles/{role}` | affectation d'un modèle ; validation **structurelle** seulement (D-M9) |
| `POST` | `/api/llm/roles/{role}/test` | appel minimal journalisé |
| `GET` | `/api/llm/roles/{role}/impact` | rayon d'invalidation du changement projeté |

Plus aucun endpoint de conflits de famille (la détection est supprimée).

### 6.3 Paramètres d'application (`.env` → admin, D-M23)

Table `app_settings` (clé/valeur typées selon le schéma `SETTING_SCHEMAS`,
D-M26 ; éditée dans la partie admin, versionnée dans `llm_config_versions`) —
inventaire complet du `.env` actuel :

| Variable `.env` | Destination |
|---|---|
| `FACTORY_DB_URL` | **reste en `.env`** — exception demandée (amorçage : la base doit exister avant la config) |
| `FACTORY_SECRET_KEY` | **reste en `.env`** — **exception signalée** : la clé de chiffrement ne peut pas vivre dans la base qu'elle protège (D-M3) |
| `FACTORY_LLM_BASE_URL`, `FACTORY_LLM_API_KEY` | **supprimées** (D-M27) — lues une seule fois par l'import (§8) pour créer le backend par défaut, puis retirées |
| `OPENAI_URL`, `OPENAI_APIKEY` | **supprimées** (D-M27) — idem |
| `OPENAI_MODEL` | réglage admin `dev_override_model` (D-M13) |
| `FACTORY_LLM_TIMEOUT`, `FACTORY_LLM_MAX_CONCURRENCY` | réglages admin (défauts globaux ; surcharge par backend) |
| `FACTORY_LLM_MAX_ATTEMPTS`, `FACTORY_LLM_RETRY_BACKOFF` | **supprimees** ; remplacees par les reglages admin `llm_max_attempts`, `llm_retry_base_delay_s`, `llm_retry_max_delay_s` (D-M25 revise) |
| `FACTORY_LLM_PHASE_CONCURRENCY`, `FACTORY_ARC_CONCURRENCY` | réglages admin |
| `FACTORY_BUDGET_USD` | réglage admin (plafond de budget) |
| `FACTORY_BATCH` | réglage admin (batch activé ; effet limité aux providers supportés) |
| `FACTORY_SECOND_CHANCE` | réglage admin (gate) |
| `FACTORY_JUDGE_PASSES`, `FACTORY_JUDGE_PASSES_REINFORCED` | réglages admin |
| `FACTORY_ARTIFACTS_DIR`, `FACTORY_PROMPTS_DIR`, `FACTORY_ARCHIVE_DIR`, `FACTORY_LOCALES_DIR` | réglages admin (chemins) |
| `FACTORY_LOG_LEVEL` | réglage admin |
| `FACTORY_DEFAULT_TARGET_LANGUAGE` | réglage admin |
| `FACTORY_TEMPORAL_ADDRESS` | réglage admin `temporal_address` |
| `FACTORY_WEB_COOKIE_SECURE`, `FACTORY_WEB_SESSION_TTL_HOURS` | réglages admin `web_cookie_secure`, `web_session_ttl_hours` |
| `FACTORY_MODELS_FILE` | **supprimé** — source d'import ponctuelle (§8) |

#### Schéma typé (`SETTING_SCHEMAS`, D-M26)

Chaque clé est décrite une fois pour toutes dans un registre applicatif
(`src/factory/llm/config_store.py::SETTING_SCHEMAS`) : **type, défaut,
contraintes**. L'API valide toute écriture contre ce registre (400 + message en
langage clair sur violation) ; la lecture rend la valeur déjà typée. Le
formulaire de l'écran « Réglages » est **généré depuis le registre** — pas de
double déclaration type/UI.

| Clé | Type | Défaut | Contraintes |
|---|---|---|---|
| `budget_usd` | `float` | `100.0` | `>= 0` (0 = sans plafond) |
| `llm_timeout_s` | `float` | `600.0` | `> 0` |
| `llm_max_concurrency` | `int` | `0` | `>= 0` (0 = illimité) |
| `llm_phase_concurrency` | `int` | `4` | `>= 0` (0 = illimité) |
| `arc_concurrency` | `int` | `2` | `>= 1` |
| `batch_enabled` | `bool` | `false` | — |
| `second_chance_enabled` | `bool` | `false` | — |
| `judge_passes` | `int` | `3` | `>= 1`, `<= 10` |
| `judge_passes_reinforced` | `int` | `10` | `>= 1`, `<= 20` |
| `artifacts_dir` | `path` | `artifacts` | repertoire relatif ou absolu, sans `..`, creable |
| `prompts_dir` | `path` | `prompts` | idem |
| `archive_dir` | `path` | `archive` | idem |
| `locales_dir` | `path` | `locales` | idem |
| `log_level` | `enum` | `INFO` | `DEBUG\|INFO\|WARNING\|ERROR\|CRITICAL` |
| `default_target_language` | `str` | `fr` | code de langue (profil connu ou code BCP-47) |
| `temporal_address` | `str` | `localhost:7233` | `hôte:port` — appliqué au démarrage du worker (redémarrage requis) |
| `web_cookie_secure` | `bool` | `true` | — |
| `web_session_ttl_hours` | `int` | `168` | `>= 1` |
| `dev_override_model` | `str\|null` | `null` | nom de modèle libre ; renseigné = bandeau « mode dev/test » (D-M13) |

Règles communes : type strict (pas de coercion silencieuse d'un `str` vers
`int`) ; bornes numériques vérifiées ; `enum` sur valeurs fermées ; `path`
relatif accepte, absolu accepte uniquement pour les quatre repertoires racine
(`artifacts_dir`, `prompts_dir`, `archive_dir`, `locales_dir` : un deploiement
Docker monte `/data/artifacts`), `..` refuse dans tous les cas ; l'ancrage d'un
chemin absolu suit la plateforme (POSIX `/...`, Windows `C:/...`) sans
normalisation croisee ; les sous-chemins
fournis par l'utilisateur (artefact lu/telecharge, `output_dir` d'export) gardent
leur propre garde de confinement, jamais affaiblie par cette permissivite ;
toute clé inconnue est refusée (pas de `extra`). Le registre porte aussi
l'**ordre d'affichage** et le **libellé d'aide** (i18n) de chaque réglage.

Notes :

- **Amorçage** : au premier démarrage, `app_settings` est rempli par les valeurs
  par défaut du schéma, puis l'import (§8) peut reprendre les valeurs de
  `.env`/`models.yaml` existants. Une configuration en base prime toujours sur
  `.env`.
- **Effet** : un changement de réglage qui touche les requêtes (passes du juge,
  budget, batch, dev override…) est journalisé et appliqué selon le même régime
  que la config (épinglage `config_version`, D-M12) ; `runs.config` enregistre
  l'instantané effectif.
- `.env.example` se réduit aux deux variables ci-dessus ; `config.py` ne porte
  plus que `db_url` + `secret_key` + lecture de `app_settings` (typée).

### 6.4 Catalogue, import/export, secrets

| Méthode | Chemin | Description |
|---|---|---|
| `GET` | `/api/llm/catalog` | catalogue enrichi (sources, fraîcheur) |
| `POST` | `/api/llm/catalog/refresh` | rafraîchit registre LiteLLM + `models.dev` (cache) |
| `GET` | `/api/llm/export` | export JSON (sans secret) |
| `GET` | `/api/llm/versions` | historique de configuration (consultation, **pas de restore** — D-M19) |
| `GET` | `/api/llm/secrets/status` | `{master_key_set, cipher_id}` |
| `POST` | `/api/llm/secrets/rotate` | rechiffrement des clés |

Contrats **structurels** (bloquants) : `max_token` entier > 0 ; `output_mode ∈
{tool_call, json_schema, auto}` ; `effort_ladder` liste ≥ 2 strictement croissante ;
`reasoning_effort`/`reasoning_budget` conformes au profil du modèle ; `thinking:
false` + `reasoning_effort` refusé. Les messages portent le vocabulaire de la
validation de configuration (`config_store`).

---

## 7. Interface

Espace **`/models`** (« Modèles »), section « Opérations » du rail. Trois écrans en
cascade (D-M14), écriture `admin` :

1. **Backends** — liste : nom, provider, protocole, `base_url`, `key_set` +
   `key_hint`, état, `models_count`, dernière interrogation. Formulaire :
   **sélecteur de backend connu (D-M30)** — presets du registre LiteLLM
   (provider, endpoint, protocole pré-remplis et verrouillés ; adresse de
   service éditable pour les presets auto-hébergés) ou entrée **« OpenAI
   Compatible »** qui ouvre seule la configuration custom : nom, provider,
   protocole, `base_url`, clé (écriture seule),
   **en-têtes additionnels (clé/valeur — D-M21)**, timeout, concurrence. Actions : tester, rafraîchir, dupliquer, désactiver,
   supprimer (409 si utilisé). Bandeau « clé maîtresse absente » si
   `FACTORY_SECRET_KEY` manquant.
2. **Modèles** — pour un backend : modèles enregistrés + « ajouter un modèle ».
   Champs : modèle (registre + listing, **saisie libre toujours possible**),
   contexte, coût (**carte du SDK, en lecture seule** — hors carte / local = 0 $),
   **profil de thinking** (options publiées par le provider → choix de l'admin),
   sortie structurée, actif.
3. **Rôles** — une carte par rôle (9 rôles), précédée de sa **carte-guide**
   (annexe 2) : backend, modèle (modèles enregistrés + saisie libre), pensée,
   mode de thinking (options du modèle), budget, plafond de sortie, échelle
   d'escalade, transport de sortie. Plus de champ « repli » (D-M17).

À droite : carte d'information du modèle (contexte, coût de la carte du SDK,
capacités, fraîcheur) ; hors carte ou local : « coût 0 $ » (D-M22).

Hors cascade : un écran **« Réglages »** porte les settings d'application (§6.3,
ex-`.env`) — budget, passes du juge, gates, chemins, concurrence, retries, log
level, langue cible, dev override (bandeau « mode dev/test » quand renseigné).

### 7.1 Escalade (encadré dans la carte « Rôles »)

L'échelle d'escalade ne concerne que le traducteur ; l'UI explique son rôle
(§5.4) et propose les paliers conformes au profil du modèle.

### 7.2 Sélection manuelle

Champ libre avec suggestions ; un identifiant hors catalogue est enregistré
`source="manual"` (métadonnées inconnues tolérées), utilisable immédiatement.

### 7.3 Test et diagnostic

`POST /api/llm/roles/{role}/test` — appel minimal journalisé (idem aujourd'hui) ;
résultat : ok/ko, modèle, latence, coût, extrait, erreur.

### 7.4 Impact sur l'invalidation

`GET /api/llm/roles/{role}/impact` : `spec` identique → « aucun effet » ;
différent → nombre de chapitres/segments invalidés + avertissement (« ce
changement re-traite le rôle, comme dans un build ») ; pour `translator`, impact
global → confirmation explicite. Le même constat alimente le **badge « corpus
déprécié »** des vues pipeline/étapes (D-M24) : le volume concerné est affiché
et une relance est **proposée**, jamais déclenchée.

### 7.5 Remplacement de l'existant

`AuditPage` → `LlmConfigCard` conservée en lecture seule + lien « Gérer dans
Modèles » ; `GET /api/system/health` affiche « N backends · N rôles · config vN » ;
`SystemPage` encart « Modèles ».

### 7.6 i18n et aide

Clés `locales/parts/73-models.en.json` ; sujets d'aide (`models.backends`,
`models.roles`, `models.thinking`, `models.impact`) ; liens d'aide et doublons
vérifiés par `i18n:check` ; les autres langues sont générées à la demande ;
mode « mots simples » respecté.

---

## 8. Ancienne migration depuis `models.yaml` — **supprimée (D-M29)**

La migration par import de fichier (backend par défaut depuis `.env`, écriture
des 9 rôles depuis `roles:`, convergence de pensée, reprise des réglages,
repli de démarrage) est **supprimée** avec le fichier lui-même (revue du
25/10). Nouveau régime :

1. La configuration se saisit **uniquement** dans la webui (écran « Modèles ») :
   Backends → Modèles → Rôles → Réglages. Il n'existe aucun autre chemin de
   saisie (plus d'import YAML, plus de lecture de fichier).
2. `GET /api/llm/export` produit un JSON versionnable sans secret (§6.4) ;
   pas de restore (D-M19) : l'export sert à l'audit et à la sauvegarde lisible.
3. Les réglages `.env` restent lisibles comme **valeurs de base** tant qu'aucun
   réglage n'est renseigné dans `app_settings` (D-M23) ; `.env` se réduit à
   `FACTORY_DB_URL` + `FACTORY_SECRET_KEY`, plus une connexion par défaut
   résiduelle pour les appels sans backend rattaché (affichage, tests).
4. **Aucun repli fichier** : un rôle non assigné échoue à l'appel avec un
   message explicite (« assignez un modèle dans la webui ») ; l'écran
   « Modèles » affiche la bannière « Configuration incomplète » tant que les
   9 rôles ne sont pas assignés.

---

## 9. Rôles, permissions, journal

| Action | `reader` | `editor` | `admin` |
|---|---|---|---|
| Lire backends / modèles / rôles / catalogue | ✅ | ✅ | ✅ |
| Tester un rôle / un backend | ❌ | ✅ | ✅ |
| Ajouter / configurer un modèle | ❌ | ❌ | ✅ |
| Affecter un modèle à un rôle | ❌ | ❌ | ✅ |
| Créer / modifier / supprimer un backend | ❌ | ❌ | ✅ |
| Importer / exporter la configuration | ❌ | ❌ | ✅ |
| Rotation de la clé maîtresse | ❌ | ❌ | ✅ |

Audit (`audit_log`, invariant 9) : `llm.backend.created|updated|deleted`,
`llm.backend.tested`, `llm.model.added|updated|deleted`, `llm.role.updated`
(ancien/nouveau `spec`, sans secret, avec `reason`), `llm.catalog.refreshed`,
`llm.config.imported`, `llm.secrets.rotated`. Le détail ne contient jamais de clé.

---

## 10. Tests

| Niveau | Objet |
|---|---|
| `tests/unit/test_secrets.py` | chiffrement/déchiffrement, mauvaise clé, `hint`, non-réversibilité |
| `tests/unit/test_config_store.py` | lecture/écriture, bump de version, validation structurelle, `spec` avec `backend:`, schéma typé `SETTING_SCHEMAS` (types, défauts, bornes, refus des clés inconnues) |
| `tests/unit/test_presets.py` | registre de presets (D-M30) : unicité, clés LiteLLM connues, un seul custom, endpoints cohérents |
| `tests/unit/test_catalog.py` | registry LiteLLM, `/models`, `models.dev`, cache/TTL, saisie manuelle |
| `tests/unit/test_effective_reasoning.py` + `tests/unit/test_llm_client.py` | profils `reasoning_options` (effort/toggle/budget), mapping vers params SDK, escalade par profil (§5.4) |
| `tests/unit/test_llm_client.py` | enveloppe SDK : params d'appel (provider, `api_base`, modèle), `output_mode`, callbacks → `llm_calls` (tentatives échouées incluses), coût SDK (0 hors carte), budget |
| `tests/web/test_llm_config.py` (réécrit) | CRUD backends/modèles/rôles, CSRF, 409 (backend/modèle utilisé), pas de clé dans les réponses, test journalisé, impact, export sans secret |
| `tests/web/test_config_import.py` | **supprimé** (D-M29 : plus d'import YAML ; le test d'export sans secret vit dans `test_llm_config.py`) |
| `tests/integration/test_translation_pipeline.py` | run avec config en base ; invalidation par changement de `spec` |
| `tests/unit/test_freeze.py` (étendu) | manifeste : `backend` + `config_version` ; lecture des anciens manifestes |

**Supprimés** (annexe 1, D-M29) : les tests de la stack famille et du modèle de
repli (`test_gateway.py`, `test_batch.py`, `test_factory.py` : blocs `fallback`),
les tests du chargement `models.yaml` (`test_roles.py` réécrit sur le modèle en
mémoire) et les tests d'import (`test_config_import.py`). La non-régression
s'évalue sur le périmètre restant (981 tests verts au 25/10).

---

## 11. Ordre d'exécution

| Jalon | Contenu | Critère de fin |
|---|---|---|
| **M1 — Socle** | tables (§3.1), migration `0015`, `secrets.py`, `config_store.py`, `cryptography` | CRUD base + tests unitaires verts |
| **M2 — Résolution** | `ModelsConfig` depuis la base ; `RoleConfig.backend_id` ; `spec` avec `backend:` ; **suppression fallback + stack famille** (annexe 1) ; remplacement des 16 `load_models(...)` | les 16 sites lisent la base ; aucun repli fichier (D-M29) |
| **M3 — API** | endpoints §6 ; audit ; `llm_calls.backend_id` (migration `0016`) ; manifeste enrichi | `tests/web/test_llm_config.py` vert |
| **M4 — UI** | trois écrans (Backends/Modèles/Rôles) + écran **Réglages** (§6.3), cartes-guide, choix de thinking, saisie manuelle, test, impact, i18n anglais + aide (autres langues à la demande) ; retouches Audit/System/santé | build front vert, `i18n:check` vert |
| **M5 — SDK LiteLLM** | dépendance `litellm==0.106.3` ; `factory/llm/client.py` enveloppant `acompletion`/`responses` ; **callbacks → `llm_calls`** (tentatives échouées incluses) ; coût natif (0 hors carte) ; suppression des params de thinking maison et du transport maison (`gateway.py`, `batch.py` → batch SDK) | tests à la frontière SDK verts + comparaison avant/après |
| **M6 — Bascule** | export JSON, `.env.example`, docs (`architecture`, `rapport`, `CHECKLIST`, `AGENTS.md` — invariant 5 requalifié), annonce de l'invalidation | run de bout en bout sur la config saisie en webui + **pilote de coût sur 20 chapitres** (D-M28) |

M1→M2→M3 indispensables ; M4 = valeur métier ; M5 = la migration SDK (cœur du
titre de ce plan) ; M6 = bascule finale. **M5 peut être avancé avant M4** si on
préfère sécuriser la couche d'appel d'abord.

---

## 12. Risques et garde-fous

| Risque | Impact | Garde-fou |
|---|---|---|
| Perte de la clé maîtresse | clés illisibles | rotation + ressaisie ; l'UI le signale |
| Invalidation de masse à la bascule | re-traduction complète | annoncée + rayon d'impact ; marquage visuel « corpus déprécié », relance **facultative** (D-M24) |
| Régression de comportement SDK vs client `httpx` maison | différences de requête (params, retries, erreurs) | tests à la frontière SDK ; comparaison sur un jeu de requêtes avant bascule (M5) |
| Conflit de famille non détecté (stack supprimée) | biais d'auto-préférence (invariant 5) | **responsabilité admin** (D-M9) + rappel dans la carte-guide du rôle `judge` |
| Modèle de repli supprimé → échec = échec | disponibilité | retries natifs du SDK ; la certitude du modèle utilisé prime (D-M17) |
| Erreur de configuration (mauvais modèle/protocole) | appels en échec | test avant enregistrement + aperçu d'impact |
| Fuite de secret | compromission compte fournisseur | chiffrement, jamais de retour, jamais de log |
| Config changée pendant un run | run incohérent | `config_version` épinglée + alerte (D-M12) |
| Dérive webui / worker Temporal | config obsolète | relecture en début d'activité (cache court, invalidation par version) |

---

## 13. Propositions annexes

1. **Profils de configuration** : jeux de rôles nommés (« local économique »,
   « qualité distante ») basculables en un clic.
2. **Tableau comparatif** : même rôle, backends différents, en regard (contexte,
   coût, thinking, coût estimé).
3. **Plafond de dépense par backend** en plus du plafond global.
4. **Sonde de capacités** : vérifier automatiquement `json_schema` vs `tool_call`
   et remplir la matrice de capacités du backend.
5. **Coût par fournisseur** : la provenance (`llm_calls.backend_id`) permet de
   mesurer le coût et la dérive par backend.
6. **Export versionné dans le dépôt** (`llm-config.json`, sans secret) : la base
   reste la source d'exécution, le dépôt porte l'historique lisible.

---

## 14. Points restant à vérifier

*(Points 12 à 18 de la revue du 23/10 — tous tranchés : 12 épinglage → **D-M18** ;
13 escalade → **§5.4 / D-M20** ; 14 repli → **D-M17** ; 15 suppression d'un modèle
→ **D-M19** ; 16 renommage de backend → **D-M19** ; 17 restore → **D-M19** ;
18 cartes-guide → **point 10** ci-dessous.)*

1. **Surface SDK exacte** : `litellm.responses()` (corps `text.format` vs
   `response_format`, `reasoning.effort` par modèle) — à valider sur un
   fournisseur réel.
2. **Batch** — **tranché** : batch **natif du SDK** là où le provider le supporte ;
   sinon pas de mode batch pour les modèles de ce provider (le client `/files` +
   `/batches` maison est supprimé).
3. **Callbacks du SDK** — **assumé** : supporté nativement par le SDK (tentatives
   échouées incluses) ; le sujet est clos.
4. **`supported_parameters` fournisseurs** : forme exacte des options de thinking
   publiées (à croiser avec `models.dev`).
5. **Coût à paliers** (`cost.tiers`) : délégué au SDK (sa carte gère les paliers) ;
   ne reste que la vérification du rendu pour les modèles concernés.
6. **Cache catalogue** : TTL (1 h fournisseur, 24 h registre) — à ajuster.
7. **Manifestes historiques** : rendu des anciens `runs.models` (avec `fallback`)
   sur la page Provenance.
8. **Placement** : `/models` dans le rail vs onglet de « Système » (ergonomie).
9. **Motif d'audit** des changements de rôle : obligatoire ou facultatif.
10. **Contenu des cartes-guide** (annexe 2) : **proposé** (rédaction autonome du
    24/10, recommandations SOTA) — pour chacun des 9 rôles : (a) les qualités
    attendues du modèle (fiabilité de sortie structurée, raisonnement, long
    contexte, coût…), (b) le thinking typique (on/off, effort/budget), (c) la
    note méthodologique du rôle `judge` (famille différente du traducteur —
    rappel d'invariant 5, sans code). La révision de l'opérateur est souhaitée
    mais **non bloquante** : ces textes sont éditables (UI/locales) sans
    migration ni impact sur les clés.

*(Hors sujet de cette migration, donc retiré : le comportement des colonnes JSON
sur SQLite vs PostgreSQL — déjà couvert par `JsonType`, utilisé sur les deux
moteurs aujourd'hui.)*

---

## 15. Fichiers touchés (prévision)

**Nouveaux** : `src/factory/llm/secrets.py`, `src/factory/llm/config_store.py`,
`src/factory/llm/catalog.py`, `src/factory/llm/client.py` (enveloppe SDK),
`src/factory/web/routers/llm.py`, `webui/src/pages/ModelsPage.tsx`,
`locales/parts/73-models.en.json` (autres langues générées à la demande),
`tests/unit/test_{secrets,config_store,catalog,llm_client,effective_reasoning}.py`
(`tests/web/test_config_import.py` : **supprimé** avec l'import, D-M29).

**Supprimés** (annexe 1) : la stack famille de `llm/roles.py` (~120 lignes) et ses
tests ; le champ `fallback` de `RoleConfig`, `gateway.py` (`models_to_try`),
`batch.py`, `schemas.py`, manifeste, `models.yaml` (**fichier, repli de démarrage
et import** — D-M29) ; les retries applicatifs d'origine
(`config.py` `llm_max_attempts`/`llm_retry_backoff`), remplaces par la politique
applicative de D-M25 revise (annexe 1f) ; tests associes.

**Modifiés** : `src/factory/db/orm.py` (+4 tables, +1 colonne), migrations
`0015`/`0016`, `llm/roles.py`, `llm/gateway.py` (remplacé par `client.py`),
`llm/factory.py`, `llm/batch.py`, `prepass/pipeline.py` (manifeste),
`orchestration/{manager,stages}.py`, `temporal/{app,deps}.py`,
`web/routers/{llm,system,review,bible}.py`, `bible/inherit.py`, `cli.py`,
`config.py` (réduit à `db_url` + `secret_key` + chargeur `app_settings`),
`pyproject.toml` (`cryptography`, `litellm`),
`webui/src/{App.tsx,api.ts,components/AppShell.tsx,pages/AuditPage.tsx,pages/SystemPage.tsx}`,
`docker-compose.yml` (retrait de `FACTORY_LLM_MAX_ATTEMPTS` et consorts),
`docs/{architecture,rapport,rapport-ui,CHECKLIST}.md`, `AGENTS.md`,
`docs/deployment.md` (inventaire des variables), `.env.example` (réduit à
`FACTORY_DB_URL` + `FACTORY_SECRET_KEY`).

---

## Annexe 1 — Ce qui est supprimé (revue du 24/10)

### a) Le modèle de repli (`fallback`)

Fonctionnalité **contreproductive** : on veut la certitude du modèle utilisé.

- `RoleConfig.fallback`, `models_to_try` (`gateway.py:778-779`), chemin batch,
  `schemas.RoleConfigOut.fallback`, champ `fallback` du manifeste, section
  `fallback` de `models.yaml` : **supprimés**.
- Un échec reste un échec : retries **applicatifs** (D-M25 revise), **jamais** de
  bascule de modèle. La provenance dit toujours exactement quel modèle a produit quoi.
- Sans effet sur le `spec` (le repli n'y figurait pas) : **aucune invalidation**.

### b) La stack de conflits de famille

La responsabilité est à l'admin (D-M9) — **plus aucune détection ni gestion** :

- `family_conflicts`, `FamilyConflict`, `_model_family`, `_same_family`,
  `_same_model_name`, `_normalized_model_name`, `_second_chance_family`,
  `_VENDOR_PREFIXES`, `_MIN_FAMILY_LEN`, `_validate_second_chance` : **supprimés**.
- `llm/factory.py` cesse d'émettre les avertissements associés.
- Les tests associés (`tests/unit/test_roles.py` — détections, contraintes de
  seconde chance) : **supprimés**.
- Le rôle `second_chance_translator` **reste** (c'est un mécanisme métier) ;
  l'invariant 5 devient une **responsabilité de l'admin**, rappelée dans la
  carte-guide du rôle `judge` — `AGENTS.md` doit refléter cette requalification.

### c) Les params de thinking maison (D-M21)

Le double dialecte de raisonnement (`metadata.enable_thinking` pour l'inférence
locale + objet `reasoning` pour OpenRouter), `reasoning_params()`, `_WIRE_EFFORTS`,
`_WIRE_EFFORTS_OPENROUTER` : **supprimés** — c'était un workaround de compatibilité
multi-modèles, désormais **natif dans le SDK**. Pour un cas spécifique (modèle
local, en-tête attendu), l'admin ajoute lui-même les en-têtes du backend
(`extra_headers`, clé/valeur) : la configuration propre à chaque modèle est de sa
responsabilité.

### d) La carte de prix maison (D-M22)

`ModelPrice`, `estimate_cost()`, section `pricing` de `models.yaml` : **supprimées**.
Le coût vient de la carte du SDK (`litellm.completion_cost`) ; un modèle hors carte
ou local est compté à **0 $**. Le plafond de budget reste appliqué sur le coût
ainsi calculé.

### e) Le client batch maison (§14.2 tranché)

`llm/batch.py` (`/files` + `/batches`) : **supprimé** — le batch est **natif du SDK**
là où le provider le supporte ; sinon pas de mode batch pour les modèles de ce
provider (la pré-passe map retombe sur les appels unitaires).

### f) Les retries applicatifs (D-M25 revise, 05/12/2026)

`FACTORY_LLM_MAX_ATTEMPTS` et `FACTORY_LLM_RETRY_BACKOFF` restent supprimes,
mais la couche unique de retry est desormais **applicative** : le SDK est emis
avec `num_retries=0` et la passerelle rejoue les pannes transitoires
(408/409/425/429/5xx, connexion, timeout). Les reglages admin
`llm_max_attempts` (1..15, defaut 3), `llm_retry_base_delay_s` (defaut 1 s) et
`llm_retry_max_delay_s` (defaut 30 s) portent la politique ; `Retry-After` est
honore, plafonne par le delai maximal. Chaque tentative franchit la porte de
debit juste avant son emission. Apres epuisement, l'echec remonte en
`LlmTransportError` (jamais `LlmResponseError`) : `complete_resilient` ne lance
pas de replay de reparation sur un 429/5xx. Aucune interaction avec la reprise
Temporal : l'echec d'appel reste un echec de fenetre. Sans effet sur le `spec`
(transport) : **aucune invalidation**.

---

## Annexe 2 — Cartes-guide par rôle (contenu proposé, recommandations SOTA)

Affichées au-dessus de chaque rôle sur l'écran « Rôles » ; information, jamais un
filtre. Contenu proposé le 24/10 (autonomie de rédaction, §14.10) — révisable
par l'opérateur, sans migration. La carte `namer` est arrivée avec le plan de
nommage (`docs/plan.md` §4.2, N6, 27/10).

Recommandations transverses SOTA :

- **Un modèle par rôle, pas un modèle pour tout** : les rôles à volume
  (`extractor`, `reviewer`) vont aux modèles économiques ; la qualité se
  concentre sur `translator`, `second_chance_translator`, `judge`, `analyst`.
- **Sortie structurée** : privilégier un modèle dont la fiabilité
  `json_schema`/tool-call est prouvée pour les rôles à sortie structurée
  (`extractor`, `analyst`, `chapter_rule_generator`, `judge`) — c'est le point
  de rupture le plus fréquent, plus que la « puissance » générale.
- **Long contexte** : fenêtre ≥ charge utile de la fenêtre + résumés + bible +
  verbatim (compter large pour `summarizer` et `extractor`) ; une fenêtre
  annoncée ≠ une fenêtre effectivement utilisable.
- **Thinking** : activé quand le rôle raisonne sur des choix (analyse,
  traduction, arbitrage) ; coupé quand le rôle extrait/remplit un gabarit —
  le thinking n'améliore pas l'extraction en volume, il double le coût.
- **Prompt caching** : le préfixe stable (invariant 3) est rentable avec des
  modèles qui facturent les tokens cachés moins chers — privilégier ces
  fournisseurs pour `translator` et `judge` (les plus appelés avec préfixe long).
- **Stabilité du juge** : température basse, passes indépendantes déjà
  agrégées par le pipeline (majorité/médiane) — ne pas monter les passes
  au-delà de ce que la stabilité justifie.

| Rôle | Qualités attendues | Thinking typique | Note méthodologique |
|---|---|---|---|
| `extractor` | long contexte (chapitre + contexte), **fiabilité absolue de sortie structurée** (alias, types, registres), coût minimal, latence faible (rôle le plus appelé) | **coupé** (ou effort `minimal` si le modèle l'exige) — l'extraction est du remplissage de gabarit ; pensée ON = coût ×2 sans gain mesuré | température basse ; modèle économique récent avec tool-call natif fiable ; pensée ON = coût ×2 sans gain mesuré ; la qualité des alias conditionne toute la suite (bible, matching) |
| `analyst` | raisonnement soigneux (alias, types, registre, relations), sortie structurée fiable, long contexte | **effort moyen à haut** (`medium`/`high`) — l'analyse de corpus engage les décisions de bible v0 | volume faible (une passe par œuvre) : le coût d'un modèle fort est amorti sur tout le corpus ; **l'audit de derive stylistique G-2** (etage LLM echantillonne aux frontieres d'arcs) appelle ce role `analyst` |
| `summarizer` | long contexte réel (fenêtre d'arc), compression fidèle sans hallucination, constance de granularité | **effort moyen** | les résumés conditionnent tout le contexte aval ; vérifier la fenêtre utile (rappel à distance), pas seulement la fenêtre annoncée |
| `translator` | qualité littéraire, respect de la bible et du guide de style, constance sur le long cours, long contexte + prompt caching | pensée **ON**, effort moyen de base, **échelle d'escalade** sur fenêtres difficiles (§5.4) | **rôle pivot** : changer son modèle invalide tout le corpus traduit (§7.4, D-M24) ; c'est ici que le budget qualité se joue |
| `second_chance_translator` | modèle **strictement plus fort** que le traducteur de base, guidé par la fenêtre flaggée + la note du juge, raisonnement poussé | pensée ON, effort **haut** | rôle **optionnel** (gate `second_chance_enabled`) ; volume très faible (fenêtres flaggées) → viser le meilleur modèle disponible |
| `judge` | qualité de jugement, respect de la grille MQM en sortie structurée, **stabilité entre passes**, bonne calibration des scores | **coupé par défaut** (le jugement est en lot : N passes × fenêtres) ; effort **bas** acceptable si publié et si le budget le suit — la stabilité prime sur la profondeur | **rappel invariant 5** : choisir un modèle d'une **autre famille** que le traducteur — le biais d'auto-préférence est le principal écueil du juge ; responsabilité de l'admin (D-M9), aucun code ne le vérifie ; calibrer sur un petit jeu annoté humainement ; **la passe de confirmation `B-4`** (`prompts/v5/judge_confirm.md`) appelle ce role `judge` |
| `reviewer` | rigueur de relecture de nomenclature, sens du détail, sortie structurée fiable (écarts + corrections) | coupé ou effort bas | contrôle de conformité, pas de raisonnement créatif ; volume moyen → modèle économique exact plutôt que puissant |
| `council` | arbitrage motivé des désaccords (juge vs reviewer), respect des règles de nomenclature, pondération des signaux | coupé ou effort bas | appelé uniquement sur désaccord → un modèle plus fort reste possible sans faire exploser le coût ; température basse |
| `chapter_rule_generator` | sortie structurée fiable (règles de chapitrage), compréhension des conventions de chapitrage multilingues | coupé ou effort bas | appel ponctuel par œuvre (assistant de règle de chapitres) ; la fiabilité de la sortie structurée prime sur tout |
| `namer` | connaissance culturelle et éditoriale de la paire de langues, sortie structurée fiable (formes avec stratégie, confiance et justification), confort en long contexte | effort **bas** suffit (la décision est courte et structurée) mais raisonnement **conservé** : une décision de nommage s'applique à toute l'œuvre et coûte cher à défaire | rôle **optionnel** (repli `analyst` tant qu'il n'est pas affecté, D-N9) ; décide les noms **une fois pour toute l'œuvre** — une mauvaise forme se propage partout : privilégier la qualité ; autre famille que `reviewer` et `council` (biais d'auto-préférence) |

---

## Annexe 3 — Contraintes reprises de l'existant (rappel)

- `RoleConfig.spec` : `model|thinking:on|effort:high|max_token:N|output:json_schema`
  → devient `<backend_id>:<model>|…` ; **sans** `fallback` (D-M17).
- Efforts de raisonnement : le vocabulaire maison (`REASONING_EFFORTS`, alias
  `mid → medium`) est **supprimé** (D-M21) ; les valeurs acceptées sont celles du
  profil `reasoning_options` du modèle (D-M16), passées telles quelles au SDK.
- `OUTPUT_MODES = ("tool_call", "json_schema", "auto")` ; défaut `tool_call`.
- `DEFAULT_EFFORT_LADDER = ("low", "mid", "high", "xhigh")` — escalade (§5.4),
  exclue du `spec` de base, variante escaladée avec `spec` distincte.
- Coût : `litellm.completion_cost` (SDK) ; hors carte / local = **0 $** (D-M22) ;
  plafond de budget conservé. Pas de prix maison.
- `runs.models` : manifeste append-only par manifest distinct (`_freeze`).
