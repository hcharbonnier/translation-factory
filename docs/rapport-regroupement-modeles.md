# Rapport — regroupement des appels LLM par modèle

**Date** : 20/10/2026 · **Statut** : **décision prise ET appliquée (O6+O7+O8)**
— revue du 20/10 (points corrigés) — juge =
`translategemma-4b-it.Q4_K_M`, écrivain =
`NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL` ; `models.yaml` réécrit, code
appliqué (rôle `reviewer`, règle de famille générale, O1, O2 bornée en équité)
**Problème** : alterner sans arrêt de modèle est coûteux, surtout pour des modèles
**locaux** (rechargement des poids à chaque bascule : dizaines de secondes). Objectif :
*dans la mesure du possible, au sein d'une même phase, regrouper les actions qui
utilisent le même modèle*.

---

## 0. Décision du 20/10 — configuration cible (O6+O7+O8)

**Schéma retenu** : écrivain gros modèle quantifié (scène + traduction +
réparation) + juge petit modèle dédié à la traduction, **2 poids résidents** :

| Rôle | Modèle cible | Famille | Slot VRAM |
|---|---|---|---|
| `translator` + réparation | **`NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL`** (décidé 20/10, « pour le moment ») | `nvidia` | slot A (permanent, ~17 Go) |
| `analyst` (scène) | = écrivain (O7) | `nvidia` | slot A |
| `judge` (QA traduction) | **`translategemma-4b-it.Q4_K_M`** | gemma | slot B (permanent, ~2,6 Go) |
| `extractor` (map pré-passe) | inchangé pour l'instant | — | ephem, avant la traduction |

**Vérifié (20/10, revu le 20/10) : `_model_family` donne `nvidia` (écrivain) ≠
`gemma` (juge, `translategemma` ramené à sa famille de base) → `family_conflict`
silencieux **à raison** ; invariant 5 satisfait au niveau des noms comme des
lignées réelles (Nemotron ≠ Gemma). La règle de famille est désormais
**générale** (inclusion : la famille de base apparaît dans le nom dérivé —
`translategemma` ⊃ `gemma`, `chatglm` ⊃ `glm`) et non une table de dérivés
connus : le garde-fou ne dépend plus d'une liste à maintenir à la main. Le
suffixe de quantification dans le nom (`UD-Q4_K_XL`) identifie proprement la
variante dans les clés d'idempotence et les manifestes (invariants 6/9).

**VRAM** : écrivain 30B-A3B UD-Q4_K_XL (~16–18 Go, MoE 3B actifs) + juge 4B
(~2,6 Go) + KV caches (fenêtres à long contexte, préfixe stable) → **24 Go
faisable mais serré** ; 32–48 Go confortable. Le MoE à 3B actifs rend aussi
l'écrivain rapide — le ping-pong avec le juge reste fluide.

**Raisonnement** : Nemotron-Lightning est un modèle de raisonnement — conserver
`thinking: true` + `effort_ladder` pour l'écrivain (coût de bascule nul avec
2 slots résidents). Attention : le pipeline envoie `metadata.enable_thinking`
(convention chat template Qwen3, voir commentaire de `models.yaml`) — vérifier
que le backend/template Nemotron accepte ce basculement, sinon adapter
`reasoning_params` (petit point d'implémentation, pas un changement
d'architecture). `mid`/`high`/`xhigh` : vérifier l'échelle acceptée par le
template Nemotron avant de fixer `effort_ladder`.

### Points de vigilance — état après application

1. **Famille gemma du juge — écrivain interdit Gemma** (invariant 5). **Corrigé** :
   la règle de famille (`llm/roles.py`) est désormais **générale** : la famille de
   base est celle qui apparaît dans le nom dérivé (`translategemma` ⊃ `gemma`,
   `chatglm` ⊃ `glm`), avec une longueur minimale de trois caractères. Plus de
   table de dérivés à maintenir à la main : le garde-fou `family_conflicts` est
   effectif sur ce couple (test :
   `tests/unit/test_roles.py::test_family_conflict_covers_derived_family`).
   Limite connue : la règle est textuelle — un dérivé qui ne reprend pas le nom
   de sa famille (`mixtral`, `ministral` pour `mistral`) n'est pas détecté ; le
   garde-fou reste un avertissement non bloquant, mieux vaut un avertissement
   superflu qu'un conflit de famille non vu.
2. **Portée du rôle `judge`** : la relecture de nomenclature de la pré-passe est
   **sortie du rôle `judge`** → **nouveau rôle `reviewer`** (l'écrivain), avec repli
   `judge` pour les configurations antérieures (`prepass/pipeline.py`,
   `prepass/review.py`). Le rôle `judge` (le 4B) ne sert plus qu'à la QA des
   fenêtres de traduction et aux sondes de contamination.
3. **Config du juge** : GGUF `Q4_K_M` (~2,6 Go) ; **sans raisonnement**
   (`thinking: false`, conformément à O8 : « un 4B sans raisonnement y est
   rapide ») — Gemma n'expose pas l'effort, `metadata.enable_thinking` y serait
   ignoré : annoncer `thinking: on` dans le `spec` surestimerait la requête
   réelle et polluerait les clés d'idempotence. Le nom de variante quantifiée
   entre dans les clés d'idempotence (invariants 6/9) — bien nommé, c'est propre ;
   l'entrée `pricing` correspondante est en place.
4. **VRAM** : écrivain 30B-A3B UD-Q4_K_XL (~16–18 Go, MoE 3B actifs) + juge 4B
   (~2,6 Go) + KV caches (fenêtres à long contexte, préfixe stable) → **24 Go
   faisable mais serré** ; 32–48 Go confortable. Le MoE à 3B actifs rend aussi
   l'écrivain rapide — le ping-pong avec le juge reste fluide.
5. **Calibration** (gate inchangé, O8) : jeu annoté + `POST /api/calibrate` ;
   si l'accord du 4B est sous le seuil → petit modèle d'une autre famille non
   Gemma (ex. petit qwen), recette « juge petit, famille ≠ écrivain » conservée.
6. **Auto-relecture de la bible** : le regroupement O7 met `analyst` (qui produit
   les décisions de nomenclature), `reviewer` (qui les relit) et `council` (qui
   tranche les désaccords) sur le **même** poids : la relecture de la bible est
   donc une auto-relecture — la limite est désormais **visible** : le garde-fou
   `family_conflicts` signale le couple `reviewer`/`analyst` (avertissement non
   bloquant, une fois par processus). Choix assumé : la relecture de la bible
   porte sur des décisions de terminologie et mérite le modèle le plus capable
   (AGENTS.md) ; si la calibration de la pré-passe montre que la relecture
   n'apporte rien, le repli est de remettre `reviewer` sur une autre famille
   (recette « vérificateur d'une autre famille », comme pour le juge).
7. **Invalidation du corpus déjà traduit** : le `spec` de `analyst` et de
   `translator` change avec le modèle → la clé d'idempotence de la traduction
   (`translation_key(context, analyst_model, translator_model)`) change → **tous
   les segments déjà traduits sont invalidés et re-traduits** (invariant 6), et
   les verdicts de QA avec eux. C'est le comportement attendu d'un changement de
   build, mais il doit être anticipé : le pilote démarre de zéro sur le corpus
   traduit. Un changement de quant plus tard a le même effet (d'où le nom de la
   variante dans le `spec`).

**Reste à décider** : rien côté configuration — le mapping `models.yaml`
(`analyst` → écrivain, `reviewer` ajouté) et la normalisation de famille sont
appliqués. Restent des **gates opérationnels** (calibration du juge, conformité
du schéma `JudgeResult` sur le 4B, VRAM effective).

---

## 1. Inventaire des appels par phase

> Le tableau ci-dessous décrit la configuration **d'avant** application (c'est
> l'inventaire du problème). L'état **après** application est le §0.

Poids distincts en jeu : **gemma-4-26b** (extractor), **unsloth/qwen3.8-27b**
(analyst · judge · council · chapter_rule_generator), **index-translate-35b**
(translator) — soit 3 modèles chargés.

| Phase | Étapes (rôle → modèle) | Motif d'appel | Bascules |
|---|---|---|---|
| Ingestion | `chapter_rule_generator` → qwen3.8 (suggestion de regex, à la demande) | isolé | 0 |
| Pré-passe — map | `extractor` → gemma (par chapitre, batch ou `fan_out`) | 1 modèle / phase | — |
| Pré-passe — résumés | `analyst` → qwen3.8 (plis chapitre→arc→œuvre) | 1 modèle / phase | — |
| Pré-passe — réduction | `analyst` → qwen3.8 (ambiguïtés) | 1 modèle / phase | — |
| Pré-passe — nomenclature | *déterministe* (romanisation) | 0 LLM | — |
| Pré-passe — guide de style | `analyst` → qwen3.8 (1 appel) | 1 modèle / phase | — |
| Pré-passe — revue | `judge` → qwen3.8 (lots, `fan_out`) **puis** `council` → qwen3.8 (arbitrages, `fan_out`) | 2 vagues déjà groupées | gemma→qwen (**1 seule bascule pour toute la pré-passe**) |
| Pré-passe — gel | *déterministe* | 0 LLM | — |
| Traduction (par fenêtre = chapitre) | `analyst` → qwen3.8 (scène) → `translator` → index (traduction) → `judge` → qwen3.8 (3 ou 10 passes //) → [`translator` → index (réparation) → `judge` → qwen3.8] × ≤2 rondes | chaîne séquentielle | **2 + 2r** par chapitre (r = rondes de réparation, 0–2) |
| Couture (M4) | `translator` → index (réparation ciblée, `retranslate_segments`) | 1 modèle | 0 |
| Audit (M4) | *déterministe* (3 contrôles) | 0 LLM | — |
| Export (M5) | *aucun* (typographie déterministe) | 0 LLM | — |
| Bench | traduction de l'échantillon (schéma ci-dessus) + sondes : par segment `translator` ×3 (orig/sub/masqué) puis `judge` ×2, segments en `fan_out` | vagues **entremêlées** | 2/segment + interleaving |

### Points de bascule, quantifiés

- **Traduction** : la séquence par fenêtre est
  `qwen(analyst) → index(translator) → qwen(judge) → [index(repair) → qwen(judge)]×r`.
  Entre deux chapitres : `judge → analyst` = **0 bascule** (mêmes poids dans la
  config actuelle). Donc **2 bascules/chapitre sans réparation, 4 avec une ronde,
  6 au pire cas**. Projection 100 chapitres (30 % à 1 ronde, 10 % à 2) :
  ≈ **300 bascules**. À 10–60 s de rechargement local (27–35 B) : **50 min à 5 h**
  de latence pure, hors inférence.
- **Sondes de contamination** (bench) : `fan_out` sur les segments alors que chaque
  segment fait `translator×3 → judge×2` → les modèles s'entremêlent en permanence
  (pire cas de thrashing). 5 sondes = jusqu'à 10 bascules au lieu de 2.
- **Arcs parallèles** (`arc_concurrency=2`, défaut) : deux chaînes séquentielles à
  des stades différents frappent le backend en même temps → interleaving
  `index/qwen` même entre chapitres. Sur un serveur local mono-modèle, c'est le
  pire scénario.
- **Escalade d'effort (C2.2)** : `escalate_effort` change le *spec*
  (`reasoning_effort`), **pas les poids** → pas de rechargement local. Sans impact
  sur le problème (les clés d'idempotence diffèrent, par design invariant 6).
- **Passes du juge** (3, ou 10 en fenêtre dure) : déjà parallèles sur un seul
  modèle → groupées. OK.
- **Fallback** (`models_to_try = [model, fallback]`) : bascule supplémentaire, mais
  uniquement sur erreur.

### Ce qui est déjà bien groupé (à ne pas casser)

- Pré-passe : une phase = un modèle ; la revue en deux vagues (`_judge` sur tous
  les lots, puis `_council` sur les désaccords) est déjà homogène par modèle,
  même si `judge` et `council` sont un jour sur des modèles différents.
- Map : mode batch (`BatchClient`, `role="extractor"`) groupé par construction.
- Couture, audit, export : mono-modèle ou sans LLM.
- Re-traduction ciblée : `translator` seul.

---

## 2. Contraintes qui limitent le regroupement

1. **Invariant 3** (contexte déterministe) : la continuité verbatim
   (`_last_translated`, `translation/pipeline.py`) lit les traductions **finales**
   du chapitre *précédent* uniquement → la fenêtre N+1 ne peut pas être traduite
   tant que la fenêtre N n'est pas finalisée (après QA + réparations). La chaîne
   `scène → traduction → juge → réparation → re-juge` est donc **strictement
   séquentielle** dans un arc : on ne peut pas faire « toutes les scènes, puis
   toutes les traductions » sans changer de matériel de continuité (changement de
   `context_hash` → invalidation/re-traduction, invariant 6).
2. **Invariant 5** (juge d'une autre famille que le traducteur) : le ping-pong
   `translator ↔ judge` est structurel ; on ne peut pas faire juger par le
   traducteur pour gagner une bascule.
3. **F8** (max 2 tentatives de réparation) : chaque ronde est vérifiée par un
   re-juge → +2 bascules par ronde, structurellement.
4. **Invariant 4** : l'analyse de scène reste une étape amont séparée (mais rien
   n'impose qu'elle soit sur un *modèle* différent du traducteur — voir O5).
5. **Invariant 6** : tout regroupement doit conserver les clés d'idempotence
   calculées sur les IDs et specs ; réordonner des appels **indépendants** est
   neutre, changer le matériel de continuité ne l'est pas.

---

## 3. Options de regroupement

### O1 — Sondes de contamination en deux vagues *(APPLIQUÉ)*
`evaluation/contamination.py` : au lieu de `translator×3 → judge×2` par segment en
`fan_out` entremêlé, exécuter **vague 1 = toutes les traductions** (translator),
**vague 2 = tous les jugements** (judge). Sémantique préservée (le juge d'un
segment dépend des traductions de *son* segment, fournies par la vague 1) ;
idempotence par clé inchangée. Gain : 2 bascules pour tout le lot, au lieu de
2/segment + thrashing.
**Appliqué (20/10)** : les deux vagues sont implémentées (`_Translated` porte les
traductions de la vague 1 vers la vague 2) ; test
`tests/unit/test_contamination.py::test_probe_groups_calls_by_model` vérifie
qu'un seul basculement subsiste sur un lot de segments.

### O2 — File d'attente « affinité modèle » dans la passerelle *(APPLIQUÉ)*
Un ordonnanceur qui agrège les appels **indépendants** par modèle avant dispatch
(fenêtre courte, ex. 50–200 ms) : arcs parallèles, lots du map, passes du juge,
arbitrages council. Ne touche jamais aux chaînes de dépendances (ordre
sémantique préservé), donc neutre pour invariant 3/6. Gain maximal en
multi-arc / multi-œuvres ; nul en mono-arc strictement séquentiel.
Complément : sur backend local mono-modèle, régler `arc_concurrency=1` pour
supprimer l'interleaving inter-arcs (compromis débit/bascules, à documenter).
**Appliqué (20/10, revu le 20/10)** : `factory/llm/affinity.py` — `ModelAffinityGate`, même
plafond que le sémaphore (`limit` requêtes en vol) mais service par affinité
(le modèle **dernièrement servi** d'abord, à défaut le lot le plus long). La
passerelle l'utilise quand le limiteur est une porte (`slot(model)`), sinon le
sémaphore reste inchangé ; le partage entre passerelles (worker Temporal,
gestionnaire de jobs) est préservé. L'ordre de service n'a aucun effet
sémantique : chaque appel est indépendant et porte sa clé d'idempotence
(invariant 6). Tests : `tests/unit/test_affinity.py`.

**Borne d'équité (revue du 20/10)** : l'affinité stricte (le dernier modèle servi
part toujours en premier) **affame l'autre modèle** — mesuré : sous un flux
continu de requêtes `writer`, une requête `judge` en file n'était **jamais**
servie ; avec un backlog de 20 requêtes `writer`, les requêtes `judge` mises en
file attendaient le vidage complet du backlog. La porte sert donc au plus
`batch` requêtes consécutives du même modèle (`batch = 8` par défaut), puis
reprend la file qui attend depuis le plus longtemps : le cache de préfixe stable
(invariant 3) est préservé, l'attente de l'autre modèle est bornée (pas de
blocage en tête de file). Le compteur de places en vol est mis à jour hors du
verrou : une annulation ne peut pas fuir de place.

### O3 — Endpoint par modèle pour les déploiements locaux *(EXCLU pour le moment)*
Éliminer le coût *au lieu de* réduire le nombre de bascules : héberger 2–3
serveurs résidents (ex. 1× gemma, 1× qwen3.8, 1× index-translate — vLLM,
llama.cpp, ou Ollama multi-modèles) et router par modèle. Aujourd'hui
`llm/factory.py` n'a qu'un `base_url` unique (`FACTORY_LLM_BASE_URL`) pour tous
les rôles. Ajouter un `base_url` **par rôle/modèle** (optionnel, défaut = URL
unique) est un petit changement de conf + passerelle. Les bascules deviennent
gratuites, la concurrence redevient un atout (prompt caching du préfixe stable
invariant 3 compris).
**Décision du 20/10 : écartée pour le moment** (contrainte d'exploitation : un
seul endpoint). Conservée en note de bas de page si le coût des bascules reste
dominant après O1/O2/O5.

### O4 — Vagues de QA sur un lot de fenêtres *(option lourde, à étudier)*
Pour un arc de k fenêtres : traductions (translator) en séquence avec continuité
sur traductions *provisoires* → jugements groupés (judge) → réparations groupées
(translator) → re-jugements groupés (judge) : ~4 bascules pour k chapitres au
lieu de 2k–6k. Contrepartie : `_last_translated` ne lit que le chapitre précédent,
donc une réparation décalée rend stale la fenêtre suivante → re-traduction par la
couture, coût attendu ≈ *p* fenêtres supplémentaires (*p* = taux de réparation).
Touches à `context_hash`, aux statuts de traduction, au checkpointing et à la
reproductibilité → à cacher derrière un flag (ex. mode « backend local ») et à
calibrer sur le pilote 100 chapitres avant adoption.

### O5 — Consolidation des rôles sur les mêmes poids *(APPLIQUÉ — règle consignée)*
Dans `models.yaml` actuel, `analyst`/`judge`/`council` partagent
`unsloth/qwen3.8-27b` : les appels scène et juge sont adjacents sans bascule.
Si `analyst` venait à être sur un 4e modèle : +1 bascule/chapitre (+2 avec
rondes). À consigner comme règle de config dans les commentaires de
`models.yaml` : *regrouper les rôles d'une même phase sur les mêmes poids
lorsque la qualité le permet ; la contrainte dure reste judge ≠ translator*.
**Appliqué (20/10)** : la règle est écrite en tête de `models.yaml` (bloc
« Architecture retenue »), et la configuration suit la règle — `analyst`,
`translator`, `reviewer`, `council` et `chapter_rule_generator` partagent le
poids de l'écrivain ; `judge` est seul sur sa famille.

### À ne pas faire
- Fusionner analyse de scène et traduction en un appel (viole l'invariant 4).
- Faire juger/réparer par le modèle traducteur (viole l'invariant 5).
- Sauter le re-juge post-réparation (viole F8 — la réparation doit être vérifiée).
- Décaler la QA sans prévoir le rework de couture (matériel de continuité stale).

### O6 — Modèles quantifiés, 2 poids résidents en permanence *(APPLIQUÉ — config ; 0 code)*
*(Décision du 20/10 : multi-endpoints exclu — O3 — cette option garde un endpoint unique.)*

Quantifier les modèles pour que **deux poids restent chargés en permanence sur le
GPU**. Les 3 modèles de la config se planifient alors en **un seul événement de
chargement sur toute la durée du pipeline** :

| Créneau | Slot A | Slot B | Besoin effectif |
|---|---|---|---|
| Pré-passe — map | gemma (extractor) | — / qwen préchargé | gemma seul |
| Pré-passe — reste | qwen (analyst/judge/council) | libre | qwen seul |
| Traduction + couture + bench + sondes | qwen | index-translate | les deux, en ping-pong |

`gemma` (extractor) n'est utilisé que pendant le map ; `chapter_rule_generator`
= qwen (à la demande). Au démarrage de la traduction : un swap gemma →
index-translate, puis qwen + index restent chauds. Le ping-pong
`translator↔judge` (2–6 bascules/chapitre, ≈ 300 sur 100 chapitres) devient une
bascule de dispatch **sans rechargement** : le coût des bascules passe d'heures
à ≈ 0, sans toucher au code (le gateway envoie déjà `model` dans la requête —
vérifier que le backend garde bien les deux modèles résidents, ex. `keep_alive`
explicite, multi-modèles vLLM/Ollama).

**Ce que ça ne résout pas** : l'alternance logique des appels reste (invariants
5 / F8) ; si la VRAM ne tient pas les deux poids **+ KV caches**, le thrashing
revient. O2 reste utile comme garde-fou (appels d'un même modèle consécutifs =
prompt caching du préfixe stable, invariant 3).

**Coûts de la quantification** :
- VRAM : Q4 ≈ 0,55 o/paramètre (27 B ≈ 15–16 Go, 35 B ≈ 19–21 Go) ; deux Q4 ≈
  33–37 Go → 48 Go ou 2×24 Go ; sur 24 Go seul il faut Q3/Q2 (risque qualité) ;
  Q8 double l'empreinte, incompatible avec 2 slots sur petite carte.
- Qualité : Q4/Q5 bien toléré sur MoE pour la traduction ; **le juge est le point
  sensible** (sortie structurée JSON/tool calls + scores MQM) : violations de
  schéma → retries (`llm_max_attempts`, coût + latence) ; calibration du juge
  (jeu annoté, AGENTS.md) à **re-refaire** sur la variante quantifiée. Plutôt
  Q5/Q6/Q8 pour le juge si la conformité schéma chute.
- Provenance (invariants 6/9) : le nom du modèle entre dans les clés
  d'idempotence et les manifestes → la variante quantifiée doit être **nommée
  comme telle** dans `models.yaml` (+ section `pricing` ajustée) ; changer de
  quant plus tard = invalidation/re-traduction. Décider **avant** le pilote
  100 chapitres.
- Bonus : la quantification accélère aussi l'inférence (bound par bande passante
  mémoire).

### O7 — Un seul modèle « écrivain » pour la traduction *(APPLIQUÉ — config)*
*(Proposition du 20/10 : un modèle plus gros/intelligent/meilleur en traduction
pour toutes les étapes dépendantes de la traduction.)*

Regrouper **analyse de scène + traduction + réparation** sur un seul gros modèle
(bloc « écrivain »), le **juge restant sur une autre famille** (bloc
« vérificateur »).

**Conflit signalé** : si la proposition inclut le juge dans le même modèle, elle
viole l'**invariant 5** (biais d'auto-préférence : un modèle note mieux ses
propres sorties → routage réparation/flag et scores MQM faussés). Par convention,
l'invariant l'emporte ; la version conforme est le découpage écrivain/vérificateur
ci-dessus. À noter que c'est plus propre qu'aujourd'hui, où `analyst` et `judge`
partagent `unsloth/qwen3.8-27b` par accident de config : la dichotomie
écrivain/vérificateur est l'esprit même de l'invariant 5.

**Gains**
1. **Qualité** : scène, traduction et réparation portées par le modèle le plus
   fort ; cohérence analyse↔traduction (invariant 4 respecté — la scène reste une
   étape amont séparée, aucun invariant n'exige un modèle distinct). La réparation
   est déjà au rôle `translator` (inchangé).
2. **Compatibilité O6** : la phase traduction = exactement 2 modèles (écrivain +
   juge) = les 2 slots résidents, sans modèle faible gardé chaud « pour tenir ».
3. **Prompt caching** (invariant 3) : scène et traduction sont consécutives et
   partagent le préfixe stable (guide de style + noyau de bible) → hits de cache
   entre les deux appels — impossible aujourd'hui (deux modèles différents).
4. **Répartition du coût** : le volume d'appels est dominé par le **juge**
   (3–10 passes par fenêtre et par ronde de QA, F3/F8), pas par le traducteur.
   Gros modèle sur le chemin traduction + juge compétent mais raisonnable.

**Points de vigilance**
1. **Force relative du juge** (décision critique) : un traducteur plus fort exige
   un juge d'une autre famille assez compétent pour ne pas flagger du bruit ni
   rater de vrais défauts. Familles candidates : `index-translate` (actuel
   traducteur, deviendrait le vérificateur) ou gemma. À trancher par la
   **calibration du juge** sur le jeu annoté (risque AGENTS.md).
2. **Rôle `analyst` partagé avec la pré-passe** (résumés, réduction, guide de
   style) : le mapper sur le gros modèle renforce la qualité de la bible
   (cohérent avec « la pré-passe mérite le plus gros investissement QA »,
   AGENTS.md) mais augmente le coût/token de ces phases. Alternative propre :
   découper un rôle `scene` (1 ligne de code + entrée `models.yaml`) et garder
   `analyst` léger en pré-passe.
3. **Auto-réparation** : un modèle corrige ses propres aveuglements moins bien
   qu'un œil tiers — déjà le cas aujourd'hui, atténué par la liste ciblée
   d'anomalies fournie par le juge (F8).
4. **Coût/token du traducteur** : chemin le plus volumineux en fenêtres ; A/B à
   mesurer au bench (grille MQM) — `models.yaml` permet la comparaison sans
   toucher au code.

**Bascules** : ≈ inchangées en nombre (2 transitions/chapitre dans les deux
schémas) ; avec O6 elles sont de toute façon gratuites — le gain est la qualité,
le prompt caching et l'usage utile des 2 slots.

### O8 — Juge petit et dédié (**APPLIQUÉ : `translategemma-4b-it.Q4_K_M`**)
*(Proposition du 20/10 : petit modèle dédié à la traduction comme juge, pour
garantir 2 modèles en VRAM dans le scénario O7. Retenu : `translategemma-4b-it`
en `Q4_K_M` — famille gemma, dédié traduction.)*

Complément d'O7 : le bloc « vérificateur » devient un **petit modèle dédié à la
traduction** (4B Q4_K_M, `thinking: false`) au lieu d'un modèle généraliste de taille
moyenne.

**Gains**
1. **VRAM décisive** : 4B Q4_K_M ≈ 2,6 Go → écrivain 27–35B Q4 (15–21 Go) +
   juge + KV caches **tiennent sur 24 Go** (deux 27–35B = 33–37 Go, hors KV).
   Tout l'espace va au modèle qui génère ; O6 devient réalisable sur une seule
   carte grand public.
2. **Volume dominant accéléré** : le juge est le rôle le plus appelé du pipeline
   (3–10 passes par fenêtre et par ronde, F3/F8) ; un 4B sans raisonnement y est
   rapide et quasi gratuit en tokens.
3. **Compétence ciblée** : un modèle de traduction juge ce qui compte le plus
   dans la grille MQM — exactitude et fidélité terminologique. Les contrôles
   déterministes couvrent déjà nombres/noms/bible/omissions/répétitions ; le juge
   n'a plus que le sémantique à trancher.

**Condition dure — famille (invariant 5)** : le juge n'est acceptable que si
l'**écrivain n'est pas de la même famille**. Choix retenu : juge gemma
(`translategemma-4b-it`) → l'écrivain doit être qwen/index/lfm…, **jamais un
Gemma ou dérivé**. Le garde-fou `family_conflicts` (`llm/roles.py`) applique
désormais une règle **générale** — la famille de base est celle qui apparaît dans
le nom dérivé (`translategemma` ⊃ `gemma`) : l'alerte se déclenche bien sur un
écrivain Gemma, sans table de dérivés à maintenir (voir §0).

**Réserves**
1. **Discrimination en haut de gamme** : un 4B devant un gros traducteur = cas
   « faible juge devant fort traducteur » ; les 3–10 passes réduisent la variance
   mais pas la faiblesse systématique → faux négatifs (défauts non vus) et faux
   positifs (réparations inutiles, coût + dérive, bornées par F8).
2. **Biais de style inter-familles** : un modèle de traduction préfère la
   fidélité littérale, un généraliste la fluidité ; le juge pourrait flagger des
   choix légitimes et tirer le style vers le littéral (dérive du long cours).
   Indépendance ≠ neutralité — à mesurer.

**Gates avant adoption**
- **Calibration obligatoire** sur le jeu annoté (protocole AGENTS.md) via
  `POST /api/calibrate` (W6.3) : si l'accord humain/machine est sous le seuil,
  monter le juge en petit modèle d'une **autre** famille (ex. petit qwen) — la
  recette reste « juge petit, famille ≠ écrivain ».
- **Conformité du schéma structuré** `JudgeResult` (tool calls sur 4B : source de
  retries `llm_max_attempts` si violations).
- Caveat bench : la sonde de contamination lit la **confiance** du juge, bruitée
  sur un 4B → scores de contamination à interpréter avec prudence.
- Passes multiples déjà en place (F3/F8) : les conserver — elles moyennent le
  bruit, pas le biais systématique.

---

## 4. Recommandations, par ordre

1. **O6 + O7 + O8 — APPLIQUÉ (20/10)** : écrivain
   **`NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL`** (scène + traduction +
   réparation) + juge **`translategemma-4b-it.Q4_K_M`** — familles `nvidia` /
   `gemma` distinctes (invariant 5 vérifié, garde-fou effectif), 2 poids
   résidents. `models.yaml` réécrit (rôle `reviewer` ajouté, `pricing` complet).
   Code : règle de famille générale, relecture de pré-passe
   sur `reviewer`, O1 (sondes en deux vagues), O2 (porte d'affinité modèle).
   Gates **opérationnels** restants : calibration du juge (jeu annoté +
   `POST /api/calibrate`), conformité du schéma `JudgeResult` sur le 4B,
   VRAM effective (24 Go serré, 32–48 Go confortable), compatibilité
   `metadata.enable_thinking` / échelle d'effort avec le template Nemotron.
2. **O5 — APPLIQUÉ** : règle de config documentée dans `models.yaml` (regrouper
   les rôles d'une phase sur les mêmes poids ; `judge` seul sur une autre
   famille).
3. **O4** — étude seulement après mesure du pilote 100 chapitres.
4. **O3** — **exclue pour le moment** (endpoint unique conservé) ; à réexaminer
   seulement si les leviers appliqués ne suffisent pas.

## 5. Mesure d'impact (avant/après)

Les matériaux existent déjà : `llm_calls` porte `model`, `latency_ms`, `run_id`.
Métrique proposée : **nombre de bascules** = transitions entre poids distincts
dans l'ordre chronologique des appels d'un `run_id` (requête SQL simple, ou
compteur ajouté plus tard à la provenance/bench). Baseline à produire sur le
pilote 100 chapitres avant/après chaque option.

Avec la configuration appliquée, la bascule attendue **par chapitre** est :
`écrivain(nvidia) → juge(gemma) → écrivain (réparation) → juge` — soit 2 à 6
transitions, mais **sans rechargement de poids** (les deux poids sont
résidents). La métrique à suivre devient donc la **latence** (`latency_ms` par
appel, `llm_calls`) plutôt que le compte de bascules ; le compte reste utile
comme signal de dérive de configuration (ex. un rôle qui bascule sur un 3e
poids).

**Invalidation (invariant 6)** : le changement de modèle de l'écrivain change
le `spec` du rôle, donc la clé d'idempotence de la traduction
(`translation_key(context, analyst_model, translator_model)`) : **tout le corpus
déjà traduit est invalidé et re-traduit**, et les verdicts de QA avec lui. La
mesure « avant/après » porte donc sur un corpus **retraduit de zéro** — c'est le
comportement d'un build, pas une régression ; à annoncer avant de lancer le
pilote 100 chapitres (coût du pilote multiplié par le corpus intégral).

## 6. Récapitulatif des changements appliqués (20/10)

| Fichier | Changement |
|---|---|
| `models.yaml` | écrivain `NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL` (`analyst`, `translator`, `council`, `chapter_rule_generator`), juge `translategemma-4b-it.Q4_K_M` (`thinking: false`, sans raisonnement), **nouveau rôle `reviewer`** (relecture de nomenclature), `pricing` des deux variantes, règle de regroupement documentée, `version: 4` |
| `src/factory/llm/roles.py` | règle de famille **générale** (inclusion : `translategemma` ⊃ `gemma`) — le garde-fou `family_conflicts` (invariant 5) devient effectif, sans table de dérivés à maintenir ; second garde-fou `reviewer` vs `analyst` (auto-relecture de la bible) |
| `src/factory/llm/affinity.py` | **nouveau** : `ModelAffinityGate` (O2) — plafond de concurrence avec affinité de modèle, **bornée** (`batch`) : l'autre modèle n'attend jamais plus de `batch` requêtes (pas de blocage en tête de file) ; compteur de places hors verrou (une annulation ne fuit pas de place) |
| `src/factory/llm/gateway.py` | acquisition de la place par modèle (`slot(model)`) quand le limiteur est une porte ; type commun `Limiter` |
| `src/factory/llm/factory.py`, `orchestration/manager.py`, `temporal/app.py` | le plafond partagé est une porte d'affinité (au lieu d'un sémaphore FIFO) ; la passerelle émet **tous** les conflits de famille |
| `src/factory/prepass/review.py`, `prepass/pipeline.py` | la relecture de nomenclature passe par le rôle `reviewer` (repli `judge` si absent) |
| `src/factory/evaluation/contamination.py` | sondes en **deux vagues** : traductions, puis jugements (O1) |
| `tests/unit/test_affinity.py` | **nouveau** : plafond, affinité, ordre d'un même modèle, annulation, **borne d'équité** |
| `tests/unit/test_roles.py` | famille dérivée (`translategemma`, `chatglm`) : conflit détecté / pas de conflit ; auto-relecture `reviewer`/`analyst` signalée |
| `tests/unit/test_review.py` | la relecture utilise bien le rôle `reviewer` |
| `tests/unit/test_contamination.py` | les appels des sondes sont groupés par modèle |
