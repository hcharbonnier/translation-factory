# Rapport — schémas JSON et contexte des requêtes LLM

**Date** : 21/10/2026 · **Statut** : **analyse rendue + correctifs implémentés**
(§11) + **vérification en profondeur au code et au backend** (§12 : état point
par point F1–F15 / R0–R15, verdicts, nouveaux constats N1–N4) + **points
restants implémentés** (§12.4 : R7, R11, R12, R13, R15 — prompts `v4`).
**Périmètre** : `src/factory/llm/` (passerelle, schémas stricts), `src/factory/context/`
(assemblage), `src/factory/models/` (modèles de sortie), tous les sites d'appel LLM
(`prepass`, `translation`, `qa`, `audit`, `evaluation`, `web`).
**Corpus de mesure** : `w001` — *Forty Millenniums of Cultivation CH 1-500*, 500
chapitres, 41 080 segments, 6,2 M caractères (SQLite de dev `factory.db`).
**Backend de mesure** : `http://192.168.0.131:8080/v1` (API OpenAI-compatible,
llama.cpp), 275 appels LLM déjà journalisés dans `llm_calls`.
**Reproduit** : le plantage du juge — `HTTP 500 « Context size has been
exceeded »` sur le rôle `judge` malgré 131 072 tokens de contexte — et son
correctif (§3.3, §11).

---

## 0. Verdict

> **Lecture** : les §0–§7 datent du **premier audit** (état mesuré *avant*
> correctifs) ; les mesures restent valides, mais plusieurs constats
> opérationnels (plafonds de sortie, transport, modèles du backend) ont depuis
> été levés. L'**état courant** est en §11–§12 ; les verdicts « à corriger /
> assumé / sans objet » sont en §12.2–§12.5.

**Sur la complexity du schéma *envoyé au modèle* : l'hypothèse ne tient pas, et
elle est mesurée. Sur la complexité du JSON que le modèle doit *générer* : le
plantage que vous décrivez est réel, reproduit, et sa cause est plus précise
que « un JSON trop complexe » — c'est le *transport* de la sortie structurée
(§3.3) et l'absence de plafond de tokens.**

1. **Poids en tokens : négligeable.** Les 12 schémas stricts du projet pèsent
   **1 915 tokens au total** ; le plus lourd (`extractor`) en fait 499. Sur une
   requête de traduction réelle, le schéma représente **1,2 %** du corps de la
   requête ; sur l'analyse de scène, 3,2 %. Le prompt et la fenêtre source
   pèsent 10 à 100 fois plus.
2. **Coût en latence : mesuré *favorable* aux schémas.** Banc A/B sur le backend
   réel, à tâche et sortie constantes : le schéma strict complet est **36 % plus
   rapide** que la même tâche sans schéma (`json_object`), parce que le décodeur
   contraint produit une sortie **36 % plus courte** (877 vs 1 381 tokens de
   sortie). Le coût par token généré est **identique** (19,8 vs 19,7 ms/token) :
   le décodage guidé n'ajoute aucun surcoût par token sur ce backend.
   *« Simplifier » un schéma déjà minimal ne change rien :* pour la traduction,
   le schéma strict et un schéma « simplifié » coûtent **exactement le même**
   (501 tokens d'entrée, sortie identique).
3. **Mais le schéma ne dit rien de la taille de la sortie.** Aucun `maxItems`
   n'est produit par `strict_json_schema` : la cardinalité de
   `JudgeResult.issues` (et des listes de l'extracteur et de l'analyse de
   scène) n'est bornée nulle part, et aucun rôle de production n'a de
   `max_token`. La sortie du juge croît donc **avec la taille de la fenêtre**,
   sans plafond — et le backend **ignore** `maxItems` quand on l'ajoute
   (mesuré : le débordement persiste).
4. **Et surtout : le transport casse.** Le modèle juge de `models.yaml`
   (`lfm2.5-8b-a1b`) **ne produit pas de `tool_call`** sur ce backend : il écrit
   l'appel d'outil en texte brut, **en boucle**, et ne produit **jamais de token
   d'arrêt**. Sans `max_tokens`, la génération défile jusqu'à saturer les
   131 072 tokens → **HTTP 500 « Context size has been exceeded »** dès
   **10 segments** de fenêtre. Ce n'est **ni la complexité du schéma** (un
   schéma trivial échoue pareil), **ni le rôle** (le rôle traduction échoue
   pareil sur ce modèle), **ni le prompt**.

**Le correctif est mesuré** : transporter le **même schéma strict** par
`response_format: {"type": "json_schema", ...}` au lieu de
`tools` + `tool_choice` → le juge passe de **588 s + HTTP 500** à **1,9 s +
sortie valide** (§3.3).

**Le ralentissement est ailleurs**, et il est important. Les causes réelles,
mesurées :

| # | Cause | Preuve | Effet |
|---|---|---|---|
| **0** | **Le juge n'émet pas de `tool_call` sur ce backend** → la génération ne s'arrête jamais → **HTTP 500 « Context size has been exceeded »** | §3.3, cas A : 588 s puis 500, avec 10 segments seulement | **le chapitre meurt** ; 4 tentatives × 10 min avant l'abandon |
| 1 | La fenêtre = **le chapitre entier** (88 segments, 5 373 tokens de source) dans **un seul appel** | `translation/pipeline.py:432` (fenêtre = chapitre) | préfill + 1 génération de 5 400 tokens, risque de troncature (aucun `max_token` sur le rôle `translator`) |
| 2 | Le juge évalue **le chapitre entier en 1 à 10 passes**, et **chaque ronde de réparation relance le sweep complet** | `qa/judge.py:124`, `translation/pipeline.py:525` | 9 à 30 appels juge par chapitre ; un appel juge mesuré : **22 331 tokens de sortie pour 4 527 d'entrée, 498 s** |
| 3 | Le conseil tranche **chaque désaccord dans un appel séparé** | `prepass/review.py:172` | **225 appels**, 525 k tokens de sortie = **84 % de toute la sortie du projet** |
| 4 | Les modèles de raisonnement **produisent 6,5 tokens de sortie par token d'entrée** (conseil : 525 k sorties pour 80 k entrées) | `llm_calls` : 265 009 entrées / 627 607 sorties sur 275 appels | la trace de raisonnement domine, pas le contexte |
| 5 | Le préfixe stable (2 073 tok) est **re-payé à chaque appel** sans cache observable | `llm_calls.cached_tokens` = 0 partout ; le backend ne renvoie pas `prompt_tokens_details` | ~4 200 tok d'entrée superflus par chapitre |

En revanche, l'audit du contexte **a trouvé de vrais défauts de suffisance** — dont
un qui rend un canal entier du pré-passe inopérant (F1). Ils sont détaillés en §5.

**Coût total d'entrée estimé pour l'œuvre** (3 passes de juge, code actuel) :
**~36 200 tokens d'entrée par chapitre → 18,1 M pour 500 chapitres.**

---

## 1. Méthode

Cinq mesures, toutes reproductibles sur le corpus et le backend de dev :

1. **Catalogue des schémas** — `factory.llm.structured.strict_json_schema` sur les
   12 modèles de sortie, tokenisés (`cl100k_base`).
2. **Poids dans le corps réel** — contexte assemblé par le code du projet pour le
   chapitre 2, corps de requête reconstruit à l'identique de
   `llm/gateway.py:_call_model` (`tools` + `tool_choice`).
3. **Banc A/B sur le backend réel** — 3 variantes × 3 répétitions entrelacées
   (A, B, C, A, B, C…) pour neutraliser la dérive de charge GPU, sur deux tâches
   (traduction, extraction) et deux modèles.
4. **Rejeu du reduce** — les extractions réelles (41 artefacts `extractor`)
   repassées dans le code actuel de `prepass/reduce.py` pour mesurer la couverture
   réelle de l'index d'alias, puis réassemblage du contexte.
5. **Reproduction du plantage du juge** — requête de juge réelle (prompt v3 +
   schéma `JudgeResult`) sur des fenêtres de 3 à 88 segments, avec et sans
   `max_tokens`, avec et sans `maxItems`, via `tools` ou via
   `response_format: json_schema` ; mesure du `finish_reason`, du nombre
   d'issues, de la validité du JSON et du comportement réel de la chaîne
   `adapter.message_content` → `extract_json` → `JudgeResult`
   (`scripts/bench_judge_output.py`).

> **Réserve de méthode** : `factory.db` a été produit par une version *antérieure*
> du code (schéma de table sans `works.archived_at`, alias canoniques sans
> espaces). Les chiffres tirés directement des tables `aliases`/`entities` de la
> base **ne reflètent pas le code actuel** ; ils ont été recalculés par rejeu
> (mesure 4 du §1) et le rapport cite les valeurs recalculées. Les colonnes
> `llm_calls` (tokens, latence) sont en revanche fiables.

---

## 2. Catalogue des schémas stricts

`strict_json_schema` (`llm/structured.py`) produit un JSON Schema strict :
références inlinées, `additionalProperties: false`, tous les champs en `required`.
Il est transmis via `tools` + `tool_choice` (function calling), jamais inliné
dans le prompt.

| Rôle | Modèle de sortie | Clés racine | Tokens (schéma) |
|---|---|---:|---:|
| `extractor` | `ChapterExtraction` | 7 | **499** |
| `analyst` (scène) | `SceneAnalysis` | 5 | 286 |
| `judge` | `JudgeResult` | 3 | 182 |
| `analyst` (style) | `StyleGuideContent` | 7 | 161 |
| `analyst` (synonymes) | `SynonymSuggestions` | 1 | 124 |
| `reviewer` | `ReviewResult` | 1 | 133 |
| `chapter_rule` | `ChapterRuleSuggestion` | 3 | 110 |
| `analyst` (type) | `TypeResolution` | 3 | 105 |
| `translator` / réparation | `TranslationOutput` | 1 | **104** |
| `council` | `CouncilDecision` | 2 | 76 |
| `analyst` (alias) | `AliasResolution` | 2 | 74 |
| `analyst` (pliage) | `SummaryFold` | 1 | 61 |
| **Total** | | | **1 915** |

Les prompts système correspondants pèsent **84 à 1 100 tokens** (mesuré :
scène 376, traduction 455, réparation 196, juge 356) — soit, pour le rôle
`translator`, un prompt **4,4 fois plus lourd que son schéma**.

### 2.1 Part du schéma dans le corps réel (chapitre 2, 88 segments)

| Rôle | system | user | schéma | **corps** | part du schéma |
|---|---:|---:|---:|---:|---:|
| `scene` | 376 | 8 199 | 284 | **8 975** | **3,2 %** |
| `translate` | 455 | 8 238 | 104 | **8 922** | **1,2 %** |
| `judge` | 356 | 6 910 | 182 | **7 577** | **2,4 %** |
| `repair` (3 segments) | 196 | 658 | 103 | 1 031 | 10,0 % |

**Conclusion §2** : le schéma est une part marginale du coût en entrée. Les
seuls cas où il pèse (>10 %) sont les requêtes très courtes (réparation
ciblée, synonymes) — où il est de toute façon négligeable en valeur absolue.

### 2.2 Redondance prompt ↔ schéma

Le prompt **redécrit la forme JSON** alors que `tool_choice` force déjà le tool :

- `prompts/v3/translate.md:26` — « Sortie : JSON strictement de la forme : `{ "translations": [...] }` »
- `translation/translator.py:61` — « Réponds UNIQUEMENT en JSON de la forme : `{ "translations": [...] }` »
- `prompts/v3/judge.md:20-28`, `prompts/v3/repair.md:12-13`, `prompts/v3/extract.md` (§7 du prompt)

Soit **2 énoncés redondants** dans le seul rôle `translator` (et un dans chacun
des autres rôles servis avec un schéma). Le code le
reconnaît déjà pour l'extracteur (`prepass/map.py:120-124` : « Le doubler
coûtait ~1k tokens de préfixe par chapitre et provoquait une dérive JSON »)
— **la correction n'a été appliquée qu'au map**, pas aux autres rôles.

---

## 3. Banc A/B : le schéma ralentit-il le décodage ?

Backend réel, `gemma-4-26b-a4b-it`, pensée coupée, 3 répétitions entrelacées.

### 3.1 Tâche « traduction » (5 segments, schéma `TranslationOutput`)

| Variante | Tokens entrée | Tokens sortie | Latence médiane | Latence min |
|---|---:|---:|---:|---:|
| **A** — schéma strict complet (état actuel) | 501 | 367 | 14 881 ms | 10 878 ms |
| **B** — schéma simplifié (à la main) | **501** | 367 | 13 971 ms | 11 246 ms |
| **C** — aucun schéma (`json_object`) | 419 | 367 | 12 436 ms | 11 582 ms |

Deux enseignements :

- **A = B au token près.** Le schéma `TranslationOutput` est déjà minimal (1 clé
  racine, 2 champs, aucune énumération) : il n'y a **rien à simplifier**. La
  simplification perçue serait un gain nul.
- **C n'est pas plus rapide** au minimum (11 582 ms contre 10 878 ms) : l'écart de
  médiane est du bruit GPU. Les 82 tokens gagnés par C ne rachètent rien.

### 3.2 Tâche « extraction » (60 segments, schéma `ChapterExtraction` — le plus lourd)

| Variante | Tokens entrée | Tokens sortie | Latence médiane | ms / token sortie |
|---|---:|---:|---:|---:|
| **A** — schéma strict complet (1 977 car) | 3 387 | **877** | **17 383 ms** | **19,8** |
| **B** — schéma simplifié (445 car) | 2 980 | 1 023 | 20 794 ms | 20,3 |
| **C** — aucun schéma (`json_object`) | 2 886 | 1 381 | 27 203 ms | 19,7 |

**Conclusion §3** : le coût par token généré est **le même** (19,7 – 20,3 ms) :
le décodage guidé n'a **aucun surcoût par token** sur ce backend. Le schéma fait
gagner **36 % de latence** et **36 % de tokens de sortie**, parce qu'il empêche
le modèle de produire du bavardage JSON non conforme. **Supprimer les schémas
dégraderait la latence d'environ un tiers sur les tâches structurées.**

> **Portée de cette conclusion** : elle est mesurée sur `gemma-4-26b-a4b-it`,
> qui **sait** émettre des `tool_call`. Le §3.3 montre que ce n'est pas vrai de
> tous les modèles : sur un modèle qui ne sait pas, le mécanisme de function
> calling ne dégrade pas la latence — il **détruit l'appel**. La règle n'est donc
> pas « garder les schémas » mais « **choisir un transport de sortie structurée
> que le modèle du rôle sait produire** ».

> Nuance : `tools`+`tool_choice` est aussi un **garant de validité** — sans lui,
> l'adaptateur doit extraire le JSON d'une réponse libre (`llm/adapter.py:extract_json`),
> avec un taux d'échec non nul qui déclencherait des reprises (2 tentatives par
> modèle, `llm/gateway.py:493`). Le schéma est donc aussi un **facteur de
> fiabilité**, pas seulement de forme.

### 3.3 Ce que le banc ne voyait pas : le transport, pas le schéma

Le banc du §3.1–3.2 mesure un modèle **capable du function calling**
(`gemma-4-26b-a4b-it`). Le rôle `judge` de `models.yaml` est
`lfm2.5-8b-a1b` — et sur ce backend, **ce modèle ne produit pas de
`tool_call`**. Reproduction (chapitre 2, contexte du juge = 131 072 tokens) :

| Cas | Requête | Latence | Sortie | `finish_reason` | Verdict |
|---|---|---:|---:|---|---|
| **A** | `tools` + `tool_choice` + `JudgeResult`, **sans** `max_tokens` (**état actuel**) | 587 682 ms | — | — | **HTTP 500 « Context size has been exceeded »** |
| **B** | idem + `max_tokens=2048` | 35 106 ms | 2 048 | `length` | `content` **vide** (2 048 tokens passés en `reasoning`) → **parse KO** |
| **C** | idem + `maxItems=20` sur `issues` | 266 002 ms | — | — | **HTTP 500** — la borne du schéma est **ignorée** |
| **D** | idem + `maxItems` + `max_tokens=4096` | 33 636 ms | 4 096 | `length` | **parse KO** |
| **E** | **`response_format: json_schema`** (schéma strict inchangé) | **1 896 ms** | **59** | **`stop`** | **VALIDE (0 issue)** — 7,7 % du contexte |

**Ce n'est pas la complexité du JSON.** Isolation de la cause :

| Test (modèle juge `lfm2.5-8b-a1b`, même prompt) | Résultat |
|---|---|
| `tools` + `JudgeResult` (schéma complet, 5 clés) | `finish=length`, **aucune tool_call** |
| `tools` + **schéma trivial** (`{issues: [string]}`) | `finish=length`, **aucune tool_call** → **le schéma n'est pas en cause** |
| `response_format: json_object` (pas de tools) | **`finish=stop`**, 172 tokens, 1,4 s |
| rôle **traduction** + `tools` (ce n'est plus le rôle juge) | `finish=length`, **aucune tool_call** → **le défaut suit le modèle** |
| `gemma-4-26b-a4b-it` + même prompt + `tools` | `finish=tool_calls`, sortie **VALIDE** |

Le modèle écrit l'appel d'outil **en texte brut** dans `content`, avec `</think>`
qui fuit et **le même bloc JSON répété en boucle**, et ne produit **jamais de
token d'arrêt**. Sans `max_tokens`, la génération continue jusqu'à saturer les
131 072 tokens : le serveur répond 500. Le « contexte plein » est donc atteint
avec seulement **10 segments** de fenêtre, alors que l'entrée n'en fait que
1 684.

**Trois modes d'échec selon le plafond** (mesurés sur la vraie chaîne de
traitement, `adapter.message_content` → `extract_json` → `JudgeResult`) :

| Plafond | Ce que la passerelle récupère | Conséquence |
|---|---|---|
| **aucun** (état actuel) | — (HTTP 500) | **plantage** ; `llm/gateway.py:530` retentit 2 × 2 = **4 fois**, ~10 min par tentative |
| 2 048 | `content` vide (tout est passé en `reasoning`) | « aucun objet JSON valide » → **erreur journalisée, nouvelle tentative** → chapitre abandonné |
| 8 192 | 6 629 car de répétition dégénérée | `extract_json` salvage le **premier** objet → `JudgeResult` **valide** : 0 issue, confiance 1.0, « no errors detected » → **verdict faux, silencieusement accepté** |

**Le correctif, mesuré** : pour la sortie structurée, remplacer
`tools` + `tool_choice` par
`response_format: {"type": "json_schema", "json_schema": {...}}` — **le même
schéma strict**, mais transporté par le décodeur guidé du backend :

| Rôle / modèle | `tools` | `response_format: json_schema` |
|---|---|---|
| juge `lfm2.5-8b-a1b`, **88 segments** | **HTTP 500** (588 s) | **1 896 ms**, 59 tok, `stop`, **VALIDE** |
| juge `lfm2.5-8b-a1b`, 10 segments | **HTTP 500** (588 s) | 2 851 ms, 366 tok, **VALIDE (3 issues)** |
| extracteur `gemma` (`ChapterExtraction`, 7 clés, listes imbriquées) | 9 347 ms, **VALIDE** | 8 708 ms, **VALIDE** |
| extracteur `lfm2.5-8b-a1b` | *(cassé)* | 6 684 ms, **VALIDE** (7 entités, 4 faits, 3 relations, 2 risques) |
| traducteur `gemma`, 88 segments | — | 168 130 ms, **VALIDE** (112 traductions), `stop` |

`response_format: json_schema` est un **remplacement à l'identique** : la
contrainte stricte est conservée, la sortie reste conforme au modèle pydantic,
et **le modèle s'arrête de lui-même**. La passerelle sait déjà émettre ce
mécanisme (`llm/gateway.py:612`, chemin texte) mais **jamais pour une sortie
structurée** — `schema is not None` déclenche toujours `tools`.

**Amplification dans le pipeline** : `translation/pipeline.py:525` — la boucle
`while True` enchaîne QA déterministe + juge (3 ou 10 passes) → routage →
réparation → **reprise de la boucle**, donc **un nouveau sweep complet du juge
sur le chapitre entier**. Avec `MAX_REPAIR_ATTEMPTS = 2`, un chapitre peut
déclencher **3 sweeps × 3 à 10 passes = 9 à 30 appels juge**, tous exposés au
débordement.

**Ce que la complexité de la sortie coûte réellement** (sans être la cause du
plantage) : la sortie du juge croît avec la taille de la fenêtre — un appel
historique mesuré (`unsloth/qwen3.8-27b`) a produit **22 331 tokens de sortie
pour 4 527 d'entrée en 498 s** ; `failed_set` (`translation/pipeline.py:547`)
prend **tous** les segments signalés, donc la réparation porte sur le chapitre
entier ; et `aggregate_judge_results` documente déjà qu'« une passe qui émet la
même issue en double ne pèse qu'une fois » (`qa/judge.py:145`) — **le code
connaît le phénomène de duplication, mais rien ne le prévient**.

---

## 4. Audit du contexte par site d'appel

Pour chaque site : **le modèle a-t-il tout ce qu'il lui faut pour trancher ?**
(suffisance) et **ne lui envoie-t-on que ce qui lui sert ?** (nécessité).

| # | Site | Rôle | Contexte reçu | Suffisant ? | Nécessaire ? |
|---|---|---|---|---|---|
| 1 | `prepass/map.py:114` | `extractor` | chapitre **sans IDs de segment** | **NON** — le schéma exige `risks[].segment_id`, le modèle l'invente (F1) | oui |
| 2 | `prepass/reduce.py:289` | `analyst` | 2 formes + types + chapitres | oui | oui |
| 3 | `prepass/reduce.py:433` | `analyst` | formes + types en conflit | oui | oui |
| 4 | `prepass/style_guide.py:52` | `analyst` | titre + distribution des registres + **3 extraits** | **FAIBLE** — 3 résumés sur 500 chapitres pour rédiger le guide de style | oui |
| 5 | `prepass/summaries.py:57` | `analyst` | 20 résumés par lot | oui | oui |
| 6 | `prepass/review.py:239` | `reviewer` | 40 décisions + collisions | oui | oui (justifications incluses : utiles) |
| 7 | `prepass/review.py:286` | `council` | **1 désaccord par appel** | oui | **NON** — 225 appels isolés au lieu d'un lot (F6) |
| 8 | `translation/scene.py:31` | `analyst` | préfixe + arc + entités + continuité + fenêtre | **PARTIEL** — les *alias* ne sont pas donnés, alors que le schéma demande « alias exact de la bible » (F4) | **NON** — le guide de style (~1 370 tok) n'est pas utile à l'analyse de scène (F10) |
| 9 | `translation/translator.py:48` | `translator` | les 5 blocs | oui | **NON** — 41 des 50 décisions du noyau concernent des entités absentes de la fenêtre (F5) |
| 10 | `qa/judge.py:114` | `judge` | entités + fenêtre + traduction candidate | **NON** — il note l'axe `style` **sans le guide de style**, et n'a ni l'arc ni la continuité (F3) | oui |
| 11 | `translation/repair.py:115` | `translator` | entités + segments fautifs | **NON** — le prompt de réparation ne reprend pas les contraintes de `translate.md` (F2) | oui (minimal assumé) |
| 12 | `ingestion/suggest.py:217` | `chapter_rule_generator` | clusters + candidats + négatifs | oui | oui |
| 13 | `bible/synonyms.py:50` | `analyst` | entité + décision + contexte | oui | oui |
| 14 | `evaluation/contamination.py:255` | `translator`/`judge` | texte court | oui | oui |

**Tableau de synthèse du contexte réel (chapitre 2, code actuel)**

| Bloc | Tokens | Contenu |
|---|---:|---|
| 0 — préfixe stable (guide de style ~1 370 + noyau bible ~670) | **2 073** | 50 décisions, 32 entités présentes dans la fenêtre |
| 1 — arc | 19 | nom + résumé d'arc |
| 2 — entités présentes | 470 | 32 entités : décision + faits à date + matrice d'appel + repères |
| 3 — continuité | 240 | résumé du chapitre précédent + 3 lignes verbatim |
| 4 — fenêtre source | **5 373** | 88 segments, 19 342 caractères |
| **Total contexte** | **8 175** | |
| Analyse de scène (system + user + schéma) | **8 975** | |
| Traduction (system + user + schéma) | **8 922** | |
| Juge, 1 passe | **7 577** | |
| **Budget par chapitre (3 passes de juge)** | **~36 200** | → **18,1 M** pour 500 chapitres |

---

## 5. Défauts trouvés

### F1 — Le canal « risques » est entièrement mort (P0, bloquant)

`prepass/map.py:_chapter_text` envoie le chapitre **sans les IDs de segment** :

```python
def _chapter_text(chapter: Chapter) -> str:
    return "\n".join(seg.source_text for seg in chapter.segments)   # pas d'ID
```

Mais `prompts/v3/extract.md` (§7) demande : « `risks` : passages à risque …
**avec `segment_id` et `note`** » et le schéma strict impose `segment_id`
(`models/prepass.py:80`). Le modèle ne peut donc pas produire d'ID valide : il
**invente**. Preuves dans les artefacts archivés :

```json
{"note": "Expression idiomatique 'like a big bad wolf eyeing a small bunny' …",
 "segment_id": "seg-1"}
{"note": "Référence culturelle : 'Forty Millenniums of Cultivation' …",
 "segment_id": "seg-002"}
```

`prepass/reduce.py:persist_risks` rejette tout ID absent de `chapter_of` (« les
IDs inconnus sont ignorés (extraction hallucinée) ») → **100 % des notes de
risque sont jetées**. Mesuré sur la base : `segment_risks` = **0 ligne**.

**Conséquences en cascade** :

- `context.assembler.window_risk_notes` → toujours vide → le bloc « REPÈRES DE
  TRADUCTION » du contexte est toujours vide ;
- `context.assembler.is_hard_window` → faux sur ce corpus (tous les segments
  sont de type `narration`, aucun `poem`/`system`) → **l'escalade d'effort C2.2
  ne se déclenche jamais** et le **juge renforcé (10 passes) ne se déclenche
  jamais** ;
- la sortie `risks` du map est **payée (tokens de sortie) et intégralement
  perdue**.

C'est le défaut le plus coûteux du rapport : il supprime un signal de QA
entier, celui qui doit piloter l'effort de raisonnement.

### F2 — Le prompt de réparation ne reprend pas les contraintes de traduction (P1)

`prompts/v3/repair.md` (14 lignes) renvoie à « Mêmes règles de sortie que la passe
de traduction » — mais **les règles de traduction sont dans `translate.md`, pas
dans `repair.md`** :

| Contrainte de `translate.md` | Présente dans `repair.md` ? |
|---|---|
| Préserver le balisage inline (`<i>`, `</i>`, `<b>`, `<br/>`) à la même position | **non** |
| Pas de guillemets typographiques (la typographie est en post-traitement) | **non** |
| Longueur proche du rythme du source | **non** |
| Pas de note de traducteur / pas de texte hors JSON | partiellement (« pas de commentaire ») |

La réparation peut donc réintroduire du balisage perdu ou des guillemets
typographiques — **et les contrôles déterministes les signaleront alors**,
provoquant une seconde ronde de réparation pour un défaut introduit par la
première. La correction est triviale : `repair.md` doit porter les contraintes
(ou les deux fichiers doivent partager un fragment de constraints versionné).

### F3 — Le juge note l'axe « style » sans le guide de style (P1)

La grille MQM du juge comporte quatre axes, dont `style` (« registre
inadapté, voix incohérente, ton décalé » — `prompts/v3/judge.md:16`). Or
`qa/judge.py:124` n'envoie que `context.blocks[2]` (entités) et
`context.blocks[4]` (fenêtre) : **le guide de style (1 371 tok) et le noyau de
bible ne sont pas transmis au juge**.

Conséquence directe : l'axe `style` est jugé sans référentiel — le juge ne peut
constater un écart de registre que par rapport à son propre arbitrage, pas par
rapport au guide de style de l'œuvre. Le même manque vaut pour le **bloc d'arc**
(le juge ne sait pas dans quel arc il se trouve) et pour la **continuité**
(il ne peut pas juger un enchaînement par rapport au chapitre précédent).

Coût de la correction : ~1 400 tokens par passe de juge, soit ~4 200 par
chapitre (3 passes) — à comparer aux 22 331 tokens de sortie d'une passe de
juge. **C'est le meilleur rapport bénéfice/coût de tout le rapport** : +4 200
tokens d'entrée pour rendre l'axe `style` réellement évaluable.

### F4 — L'analyse de scène demande des alias que le contexte ne fournit pas (P1)

`models/translation.py:15` documente `Speaker.entity` comme « **alias exact de la
bible**, ou `"unknown"` ». Or le bloc « ENTITÉS PRÉSENTES » ne liste que la
**forme canonique** (`context/assembler.py:261`) : jamais les alias. L'analyste
ne peut donc pas produire un alias ; il produit soit la forme canonique (parfois
absente de la table d'alias), soit `"unknown"`.

Impact mesuré sur le corpus réel : 44 des 272 alias produits par le reduce
(16 %) ne sont **pas** des sous-chaînes verbatim du corpus (compositions du
modèle : « Ou Yeming's wife », « Crystal rail train », « Elder Heaven's
Provenance »…). Ces entités-là ne sont **jamais détectées** par l'index
Aho-Corasick, quelle que soit la fenêtre. Et pour les 84 % valides, l'analyste
ne connaît que la forme canonique.

### F5 — Le noyau de bible envoie 41 décisions sur 50 sans rapport avec la fenêtre (P1)

`context/assembler.py:CORE_DECISION_LIMIT = 50` sélectionne les 50 décisions
les plus fréquentes **de l'œuvre entière**. Sur le chapitre 2 : 32 entités
présentes, dont **9 seulement** figurent dans le noyau → **41 décisions
concernent des entités absentes de la fenêtre** (≈ 600 tokens sur ~700).

La finalité — anticiper un nom propre que l'index n'a pas détecté — est légitime,
mais elle est déjà couverte par le bloc « ENTITÉS PRÉSENTES » dès que la
détection fonctionne. Le noyau devrait être **conditionné à la fenêtre**
(entités présentes + les N plus fréquentes *non* présentes) et non un top-50
global, figé pour toute l'œuvre.

Second point, plus mineur : les 9 entités présentes **et** dans le noyau sont
écrites deux fois (ligne « label → target » identique dans les blocs 0 et 2),
soit ~110 tokens redondants par appel.

### F6 — Le conseil tranche les désaccords un par un (P0 coût)

`prepass/review.py:172` : `_one(verdict)` → **un appel LLM par désaccord**. Sur
le dernier pré-passe : **225 appels**, dont 173 sur `gemma-4-26b-a4b-it` et 52
sur `unsloth/qwen3.8-27b`, pour 80 017 tokens d'entrée et **525 000 tokens de
sortie** — soit **84 % de toute la production de tokens du projet**, avec une
latence moyenne de 36 s (max 358 s) par appel.

Un appel « conseil » reçoit **540 tokens d'entrée** et produit **11 290 tokens
de sortie** (effort `xhigh` du rôle `council`) pour trancher *une* forme cible.
Deux corrections immédiate :

- **lots** : arbitrer N désaccords dans un seul appel (comme le fait déjà le
  relecteur, `JUDGE_CHUNK = 40`) → 225 appels deviennent ~10 ;
- **effort** : `xhigh` est disproportionné pour « choisir entre deux formes
  cibles » ; `mid` suffit.

### F7 — Le résumé d'arc est dans le prompt mais pas dans le `context_hash` (P1, invariant 6)

`context/assembler.py:_context_hash` hache les blocs 3–5, la version de bible,
la version de prompt et le modèle. Le **bloc 1 (résumé d'arc)** n'y figure pas :
ni sa référence, ni sa version. Or il est injecté dans le prompt de chaque
chapitre de l'arc (`_block_arc`). **Une correction du résumé d'arc ne change
donc pas le `context_hash` et ne ré-invalidait pas les traductions de l'arc** —
trou de l'invariant 6 (« invalidation comme dans un build »).

À noter, dans l'autre sens : `bible_version` étant un maximum global, *toute*
évolution de la bible change le hash → invalidation **globale** là où
l'invalidation ciblée serait possible. Les deux se combinent mal : trop large
(global) et troué (arc).

### F8 — Le préfixe stable est re-payé à chaque appel, sans cache observable (P1)

Le préfixe (2 073 tok) est conçu pour le prompt caching (invariant 3). Mesure :

- `llm_calls.cached_tokens` = **0** sur les 275 appels journalisés ;
- le backend ne renvoie **même pas** `prompt_tokens_details` dans `usage` (vérifié
  sur une requête brute : `usage` = `{prompt_tokens, completion_tokens,
  total_tokens}`) → le cache de préfixe n'est **pas mesurable** sur ce backend.

Ce n'est pas un défaut de code, mais une **hypothèse d'architecture invalidée** :
le préfixe stable est traité comme gratuit alors qu'il est re-pré-rempli à chaque
appel. Conséquence : 2 × 2 073 ≈ **4 150 tokens d'entrée superflus par
chapitre** (2 075 M pour l'œuvre) — soit 11 % du budget d'entrée, pour un bloc
qui n'est utile qu'en partie (F5).

### F9 — Le guide de style est un bloc de prose brut, sans structure (P2)

`context/assembler.py:216` fait `f"{key}: {value}"` sur le dict du guide de
style. `register_by_scene` (480 tokens, le 2ᵉ poste du préfixe) est donc
injecté comme un **repr Python** (`{'dialogue': '…', 'narration': '…'}`), pas
comme une section lisible. Décomposition mesurée du guide (1 371 tokens) :
voix 182 + temps 139 + registre par scène 480 = **801 tokens** réellement
utilisables par le traducteur ; conventions spécifiques (chengyu 145, poésie
135, onomatopées 121, messages système 144) = **545 tokens** qui ne concernent
qu'une minorité de fenêtres.

### F10 — L'analyse de scène reçoit 1 371 tokens de guide de style qu'elle n'utilise pas (P2)

Le prompt de scène (`prompts/v3/scene.md`) demande les locuteurs, le registre,
les implicites, les références et les risques. Le guide de style n'y sert à rien
(le style est judge's job et traducteur's job). Il est pourtant dans le préfixe
partagé. Séparer le préfixe en « préfixe-scène » et « préfixe-traduction »
retirerait 1 371 tokens des ~9 000 tokens d'entrée de l'analyse de scène
(**15 %**).

### F11 — La fenêtre du juge n'est pas bornée (P0 coût)

`qa/judge.py:114` envoie la fenêtre **entière** et **toutes** les traductions.
Sur le chapitre 2 : 6 910 tokens d'entrée, et le juge a produit **22 331 tokens
de sortie** en **498 secondes** sur un appel mesuré. Rien ne borne le nombre
d'issues par passe : `JudgeResult.issues` est une liste libre. Sur 88 segments,
le juge énumère tous les défauts qu'il trouve, y compris les micro-défauts ;
la **majorité stricte** sur 3 (ou 10) passes de telles listes ne converge pas
vers un signal, elle converge vers du bruit coûteux.

Le relecteur de nomenclature sait déjà faire ce découpage (`JUDGE_CHUNK = 40`) :
le juge de traduction ne le fait pas. **Découper le juge en lots de 15–25
segments** rend le coût linéaire au lieu de quadratique (la sortie du juge
croit avec le nombre de segments), supprime le risque de troncature et permet
enfin d'exploiter le mode renforcé (10 passes) qui n'a jamais été atteint.

### F12 — Aucun plafond de sortie sur les rôles de production (P1)

`models.yaml` ne fixe `max_token` que pour `chapter_rule_generator` (512). Ni
`translator`, ni `analyst`, ni `judge` n'ont de plafond : une génération peut
dériver (le `judge` a produit 22 331 tokens sur un seul appel). Le rôle
`council` non plus, alors que sa trace de raisonnement est le premier poste de
coût du projet.

Avec le juge, l'absence de plafond est ce qui transforme un modèle qui ne
s'arrête pas en **débordement de contexte** : sans `max_tokens`, la génération
déroule jusqu'aux 131 072 tokens et le serveur répond 500 ; avec un plafond, la
réponse revient mais **tronquée** — et une troncature en pleine chaîne JSON
donne soit un parse KO, soit un verdict faux salvé par `extract_json`
(§3.3). Le plafond ne corrige pas la cause, il **borne le symptôme**.

### F13 — Le transport de la sortie structurée casse sur le modèle juge (P0, bloquant)

`llm/gateway.py:604` envoie **toujours** `tools` + `tool_choice` dès qu'un
schéma est fourni. Or le modèle juge de `models.yaml` (`lfm2.5-8b-a1b`) **ne
produit pas de `tool_call` sur ce backend** : il écrit l'appel d'outil en texte
brut, en boucle, et ne produit jamais de token d'arrêt. Conséquence directe :
**HTTP 500 « Context size has been exceeded »** et abandon du chapitre.

Ce n'est **ni la complexité du schéma** (un schéma trivial échoue aussi), **ni
le rôle** (le rôle traduction échoue de la même façon sur ce modèle), **ni une
particularité du prompt** : c'est une incompatibilité **modèle × transport**,
et elle est silencieuse — le gateway journalise 4 tentatives en `status="error"`
puis lève `LlmError`, sans signal clair.

Le remède existe et il est **à l'identique** : `response_format: {"type":
"json_schema", "json_schema": {...}}` transporte le même schéma strict par le
décodeur guidé du backend. Mesuré : le juge passe de **588 s + HTTP 500** à
**1,9 s + sortie valide** (§3.3).

### F14 — Les listes de sortie ne sont bornées nulle part (P1)

`strict_json_schema` (`llm/structured.py:72`) produit `additionalProperties:
false` et `required` sur tous les objets, mais **aucun `maxItems`** : rien ne
borne la cardinalité de `JudgeResult.issues`, ni de `ChapterExtraction.entities`
/ `facts` / `relations` / `risks`, ni de `SceneAnalysis.speakers` / `references`
/ `risk_segments`. La taille de la sortie croît donc **avec la taille de la
fenêtre**, sans plafond.

Et le backend **n'applique pas** `maxItems` : le test C du §3.3 (ajout de
`maxItems: 20` sur `issues`) **déborde toujours** le contexte. La borne doit
venir du **transport** (F13) et du **plafond de requête** (F12), pas du schéma.

### F15 — La sortie du juge n'a aucun garde-fou anti-boucle (P1)

Les contrôles déterministes vérifient les **traductions** contre les boucles de
génération (`qa/deterministic.py`, « répétitions et boucles »), mais **rien ne
vérifie la sortie du juge**. Or `aggregate_judge_results` (`qa/judge.py:145`)
documente explicitement le cas « une passe qui émet la même issue en double » :
le code **anticipe** la duplication mais ne la **prévient** pas.

Conséquence mesurée : avec un plafond de 8 192 tokens, la sortie dégénérée
contient le même bloc JSON répété ; `extract_json` salvage le premier objet et
renvoie un `JudgeResult` **valide** : 0 issue, confiance 1.0, « no errors
detected ». Le pipeline accepte le chapitre — **un QA faux négatif, silencieux**,
bien plus coûteux qu'un plantage.

---

## 6. Ce qui cause vraiment la lenteur — classement

| Rang | Cause | Levier | Gain estimé |
|---:|---|---|---|
| **0** | **Le juge n'émet pas de `tool_call`** → génération sans fin → 500 « contexte dépassé » → 4 tentatives | **basculer la sortie structurée sur `response_format: json_schema`** (F13) | le chapitre **aboutit** ; 588 s + 500 → 1,9 s |
| 1 | Juge non borné : 1–10 passes sur le chapitre entier, **relancées à chaque ronde de réparation** (F11) | lots de 15–25 segments | sortie du juge ÷ 4 à ÷ 10 ; ~1 h par chapitre évitée sur les fenêtres à enjeu |
| 2 | Conseil : 225 appels unitaires à `xhigh` (F6) | lots de 40 + effort `mid` | 84 % de la sortie du projet → ~15 % |
| 3 | Raisonnement non calibré : le conseil produit **6,5 tokens de sortie par token d'entrée** | `max_token` sur `analyst`/`judge`/`council` (F12) ; effort `mid` par défaut | bornage de la trace |
| 4 | Fenêtre = chapitre entier, sans `max_token` (§0, ligne 1 + F12) | sous-fenêtres de 20–30 segments | préfill et génération ÷ 3 ; plus de troncature |
| 5 | Préfixe re-pré-rempli sans cache (F8) | préfixe conditionné à la fenêtre (F5) + version compacte du guide (F9) | ~4 000 tok d'entrée par chapitre |
| 6 | Rôles de `models.yaml` non chargés sur le backend (§7) | aligner `models.yaml` sur les modèles disponibles | évite 225 erreurs 500 |

**Le schéma JSON n'apparaît pas dans ce classement.** Il est déjà optimisé
(§3.1–3.2) et son coût est marginal (§2). **Ce qui casse, c'est le transport
qui le porte** (F13) et l'absence de plafond (F12, F14).

---

## 7. Constat opérationnel : `models.yaml` vs backend — **résolu** (re-vérifié le 21/10)

**Au premier audit** : le modèle écrivain de `models.yaml` (Nemotron 30B) ne se
chargeait pas sur le backend —

```
POST /chat/completions  model=NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL
→ HTTP 500 : "allocating 23959.68 MiB on device 0: cudaMalloc failed: out of memory"
```

— et les 275 appels journalisés avaient été servis par `gemma-4-26b-a4b-it`,
`unsloth/qwen3.8-27b` et `lfm2.5-8b-a1b` : configuration effective et
configuration déclarée divergaient.

**Re-vérification (21/10, soir — §12.1)** : `GET /v1/models` sert désormais
`NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL` **et** les modèles des rôles
(`gemma-4-26b-a4b-it`, `lfm2.5-8b-a1b`, `unsloth/qwen3.8-27b`…). Sonde de
complétion réelle : **640 ms**, `finish_reason=stop`, réponse présente. Le
constat OOM est **tombé** (équipement) : **R4 est clos**, les rôles `analyst`,
`translator`, `reviewer` et `council` sont servis.

**Nuance mesurée (N1, §12.3)** : Nemotron est un modèle de raisonnement — sous
`response_format: json_schema`, il place le JSON dans `reasoning` et laisse
`content` vide (vérifié sur un schéma `TranslationOutput`). L'état actuel le
couvre : `llm/adapter.py:message_candidates` tente `tool_calls` → `content` →
`reasoning` (§11.5). Avec un `max_tokens` trop bas, tout le budget part en
`reasoning` → `finish_reason=length` → sortie structurée tronquée **refusée**
puis rejouée (§11.2) — comportement correct, mais les plafonds des rôles
Nemotron (§11.4) doivent rester au-dessus de la trace de raisonnement mesurée.

Corollaire mesuré, toujours valable : le chat template Qwen3 **refuse
`reasoning_effort: "mid"`**
(`Supported types are xhigh (default), medium, and low`). La passerelle
mappe correctement `mid → medium` (`llm/gateway.py:86`), mais tout appelant
qui contourne `LlmGateway` (bancs d'essai, webui) doit respecter ce mapping.

---

## 8. Recommandations

> **État au 21/10 (vérifié au code et au backend — §12, puis implémenté)** :
> **R0–R3, R5, R6, R9, R10** implémentés et vérifiés (§11) ; **R4** clos (§7) ;
> **R7, R11, R12, R13, R15** implémentés en seconde passe (§12.4 : prompts `v4`
> avec fragment de contraintes partagé, `CONTEXT_RENDER_VERSION`,
> `STYLE_INPUT_VERSION`, préfixe-scène). **R8** (F5) volontairement non corrigé
> (assumé, §11.8) ; **R14** couvert par R12. Détails : §12.2–§12.6.



### P0 — corrections (bruit, exactitude, coût structurel)

| # | Action | Fichiers | Effet |
|---|---|---|---|
| **R0** | **Basculer la sortie structurée sur `response_format: json_schema`** au lieu de `tools` + `tool_choice` — même schéma strict, transport par le décodeur guidé | `llm/gateway.py:604-611` (nouvelle branche `response_format` quand `schema is not None`), `llm/adapter.py:message_content` | **débloque le juge** : 588 s + HTTP 500 → **1,9 s + sortie valide** ; supprime le mode de plantage F13 (F13) |
| **R1** | **Donner les IDs de segment à l'extracteur** (préfixer chaque segment par `[segment_id]`) — ou, à défaut, rendre `risks` adressable par une citation résolue **mécaniquement** dans le texte source | `prepass/map.py:_chapter_text`, `prompts/v*/extract.md` | ressuscite le canal risques → escalade d'effort C2.2 et juge renforcé (F1) |
| **R2** | **Découper le juge en lots** de 15–25 segments, comme le relecteur | `qa/judge.py:judge_window` | sortie du judge ÷ 4 à ÷ 10 (F11) |
| **R3** | **Grouper les arbitrages du conseil** par lots de 20–40 désaccords + effort `mid` | `prepass/review.py:review_decisions`, `models.yaml` | 225 appels → ~10 ; 84 % de la sortie → ~15 % (F6) |
| **R4** | **Aligner `models.yaml` sur les modèles réellement disponibles** et vérifier que le modèle écrivain se charge (gate de VRAM) | `models.yaml` | supprime un échec silencieux de 100 % des appels (§7) |

### P1 — contexte : ce qu'il faut ajouter et ce qu'il faut retirer

| # | Action | Effet |
|---|---|---|
| **R5** | **Fixer `max_token` sur tous les rôles de production** (juge 4 096, analyste 8 192, traducteur 16 384, extracteur 8 192, conseil 2 048) | borne la trace de raisonnement et transforme un débordement de contexte en troncature propre (F12) |
| **R6** | **Donner le guide de style au juge** (au minimum `voice` + `tense` + `register_by_scene`) | rend l'axe `style` de la grille MQM jugeable (F3) |
| **R7** | **Porter les contraintes de `translate.md` dans `repair.md`** (balisage inline, pas de guillemets typographiques, rythme) | supprime les défauts introduits par la réparation (F2) |
| **R8** | **Conditionner le noyau de bible à la fenêtre** (présentes + N plus fréquentes absentes) au lieu d'un top-50 global | −600 tok par appel (F5) |
| **R9** | **Donner les alias à l'analyse de scène** (colonne « alias » dans le bloc entités) et ajouter le résumé d'arc au `context_hash` | corrige F4 et F7 (trou invariant 6) |
| **R10** | **Ajouter un garde-fou anti-boucle sur la sortie du juge** : rejeter une passe dont une clé `(segment_id, category, severity)` dépasse N occurrences, ou dont le nombre d'issues dépasse un plafond | supprime le **verdict faux silencieux** (F15) |
| **R11** | **Supprimer la description en prose de la forme JSON** dans les prompts servis avec un schéma | ~150 tok par appel ; supprime l'écho du schéma dans la sortie (§2.2) |

### P2 — structure

| # | Action | Effet |
|---|---|---|
| **R12** | Scinder le préfixe stable en « préfixe-scène » (sans guide de style) et « préfixe-traduction » | −1 370 tok sur l'analyse de scène (F10) |
| **R13** | Structurer le guide de style (section par clé, pas un repr de dict) et n'en garder qu'une version condensée dans le préfixe | −400 à −800 tok (F9) |
| **R14** | Séparer la version « guide » (~1 370 tok) de la version « noyau de bible » (~700 tok) pour pouvoir n'envoyer que la première à l'analyse de scène | idem R12 |
| **R15** | Échantillonner le guide de style sur plus de 3 chapitres (distribution + K échantillons) | guide de style plus fiable (site 4 du §4) |

---

## 9. Ce qu'il ne faut pas faire

- **Supprimer les schémas JSON** ou les remplacer par du `json_object` : mesuré,
  c'est **+36 % de latence** et **+36 % de tokens de sortie** sur les tâches
  structurées, plus un risque d'échec de parsing (reprises, 2 tentatives par
  modèle). Le **schéma** n'est pas le problème ; le **transport** l'est (§3.3).
- **« Simplifier » les schémas de sortie** : `TranslationOutput` est déjà minimal
  (104 tokens) et le « schéma simplifié » à la main coûte **exactement le
  même** (501 tokens d'entrée, sortie identique). L'effort serait nul — et le
  schéma trivial **échoue exactement de la même façon** que le schéma complet
  sur le modèle juge (cas C du §3.3).
- **Compenser le plantage par un `max_token` bas** : sans plafond, 500 ; avec
  un plafond, parse KO ; avec un plafond haut, **verdict faux silencieux**
  (§3.3). Le plafond est un filet, pas un correctif : R0 d'abord.
- **Réduire le contexte « pour aller plus vite »** : le problème n'est pas la
  taille du contexte, c'est qu'une partie est inutile (F5, F10) et qu'une
  partie manque (F3, F4). Réduire uniformément dégraderait la qualité sans
  gagner grand-chose.
- **Compter sur le prompt caching** tant que le backend ne renvoie pas
  `prompt_tokens_details` : le préfixe est aujourd'hui un coût par appel (F8).

---

## 10. Protocole de validation des corrections

Chaque recommandation doit être validée par une mesure avant d'être adoptée.
Protocole proposé (identique à celui du §3, reproductible) :

| Mesure | Indicateur | Cible |
|---|---|---|
| **Taux de plantage du juge** | `llm_calls` en `status="error"` sur le rôle `judge` | **0** ; avant correctif : 100 % (HTTP 500) — **atteint** (§11.6) |
| Latence par chapitre (bout en bout) | s/chapitre | ÷ 2 après R0+R2+R3 |
| Tokens de sortie par rôle | `llm_calls.output_tokens` | conseil < 20 % du total |
| Couverture du canal risques | `segment_risks` non vide après R1 | > 0 ; `is_hard_window` vrai sur ≥ 5 % des fenêtres |
| Écart de contexte | tokens d'entrée / chapitre | 36 200 → < 25 000 |
| Verdict faux silencieux | passes de juge dont la sortie contient une répétition | 0 (garde-fou R10) |
| Non-régression qualité | MQM + accord humain (protocole AGENTS.md) | pas de baisse sur `accuracy`/`terminology` |

Le banc est versionné (`scripts/bench_llm_schema.py`) : il envoie A/B/C
entrelacés au backend réel et compare médiane, minimum, tokens d'entrée/sortie
et taux de parsing conforme. La reproduction du plantage et la validation du
correctif R0 sont dans `scripts/bench_judge_output.py`.

---

## 11. Implémentation du correctif (21/10/2026)

Le correctif du plantage du juge est implémenté. Quatre leviers, du plus
structurant au plus défensif.

### 11.1 Transport de la sortie structurée — `output_mode` (R0)

**Cause** : la passerelle envoyait **toujours** `tools` + `tool_choice` dès qu'un
schéma était fourni (`llm/gateway.py`). Le modèle juge ne produit pas de
*tool call* : il écrit l'appel en texte, en boucle, et ne s'arrête jamais.

**Correctif** : le transport devient un réglage **par rôle** (`models.yaml`),
et les deux transports portent **le même schéma strict**.

| Mode | Requête | Quand |
|---|---|---|
| `tool_call` | `tools` + `tool_choice` (réponse dans `tool_calls[0].function.arguments`) | défaut historique |
| `json_schema` | `response_format: {type: json_schema, json_schema: {strict: true, schema: …}}` (réponse dans `content`) | aucun *tool call* requis |
| `auto` | `json_schema` d'abord, repli automatique sur `tool_call` si le backend refuse le champ | **retenu pour tous les rôles** |

- `llm/structured.py` — `build_json_schema_response()` : le `response_format`
  porte le schéma strict **identique** à celui du tool (même fonction
  `strict_json_schema`).
- `llm/roles.py` — `RoleConfig.output_mode`, validation au chargement, et
  **entrée dans le `spec`** : changer de transport change l'identifiant
  effectif du rôle → les résultats sont invalidés et re-traités (invariant 6).
  Le repli automatique, lui, est une dégradation de **livraison** (comme le
  timeout) : il n'entre pas dans le `spec`.
- `llm/gateway.py` — sélection du transport, repli `auto` (mémorisé pour le
  run : un backend qui a refusé n'est pas re-testé), et refus explicite du
  repli en mode `json_schema` strict (choix opérateur).
- `llm/batch.py` — même transport que la voie synchrone (symétrie, invariant 9) ;
  le lot étant hors-ligne, il n'y a pas de repli en cours de route : un backend
  qui refuse le champ fait échouer la requête du lot, reprise par la voie
  synchrone.

### 11.2 Sortie structurée tronquée : refusée, jamais « sauvée » (F15)

`finish_reason: length` (plafond `max_tokens` atteint) signifie que la sortie
est **incomplète**. La « sauver » — extraire le premier objet JSON équilibré —
produisait un **verdict faux** (0 issue, confiance 0.0) **silencieusement
accepté** : mesuré, une passe tronquée était ainsi enregistrée `ok` dans
`llm_calls`.

La passerelle refuse désormais toute sortie structurée tronquée : la tentative
est journalisée `status="error"` puis rejouée (repli de modèle inclus). En
sortie **texte**, la troncature reste légitime (le texte est rendu tel quel).

### 11.3 Lotissement de la fenêtre de judge (R2)

**Mesuré** : la sortie du juge croît **linéairement** avec la fenêtre — une
passe sur 88 segments produit jusqu'à **39 000 tokens** et **645 issues** (une
description de 9 551 caractères) en 293 s. Le décodeur du backend **ignore**
`maxItems` **et** `maxLength` (mesuré : sortie identique avec et sans bornes) :
**la seule borne possible est la taille de la fenêtre**.

- `qa/judge.py` — `JUDGE_BATCH_SIZE = 25` : la fenêtre est découpée en lots,
  chaque lot est jugé indépendamment (mêmes amorces, même majorité), les
  résultats sont concaténés. La clé d'idempotence d'une passe inclut
  l'empreinte des traductions du lot : un découpage différent ⇒ des clés
  différentes ⇒ re-jugement (invariant 6).
- `context/assembler.py` — `slice_context()` : restriction de la fenêtre source
  à un lot, le reste du contexte (préfixe stable, arc, entités, continuité)
  est conservé.
- `qa/judge.py` — garde-fou anti-boucle : dédoublonnage par clé de vote
  `(segment_id, category, severity)` (sans perte pour l'agrégation, qui ne
  compte déjà qu'un vote par clé et par passe) et plafond de 200 issues.

### 11.4 Plafonds de sortie par rôle (R5)

`models.yaml` (version 5) : `max_token` sur tous les rôles de production, au
-dessus des tailles mesurées.

| Rôle | `max_token` | Mesure |
|---|---:|---|
| `extractor` | 8 192 | sortie ≤ 5 751 (chapitre) |
| `analyst` / `reviewer` / `council` | 16 384 | trace `xhigh` ≤ 11 290 |
| `translator` | 32 768 | un chapitre = 88 segments ≈ 5 400 tokens |
| `judge` | 16 384 | sortie saine 59–887 ; lot de 25 segments ≈ 11 000 |

### 11.5 Extraction multi-candidats (robustesse)

Un message peut porter la sortie à plusieurs endroits (arguments du *tool call*,
`content`, `reasoning`). En sortie structurée, la passerelle et le client batch
retiennent le premier champ **exploitable** (celui d'où l'on peut extraire un
objet JSON), pas le premier champ présent : une sortie tronquée dans le champ
principal ne fait plus échouer l'appel quand un autre champ porte la réponse.

### 11.6 Vérification sur le backend réel

Vrai pipeline (`LlmGateway` + `models.yaml` + `qa.judge.judge_window`), chapitre
2 du corpus (88 segments), modèle juge `lfm2.5-8b-a1b` :

| Mesure | Avant | Après |
|---|---:|---:|
| Issue du transport | `tools` (function calling) | `response_format: json_schema` |
| Appels de juge (3 passes) | 1 appel / fenêtre | 12 appels (4 lots × 3 passes) |
| Résultat | **HTTP 500 — Context size has been exceeded** (588 s) | **OK** — 163 s, 0 erreur fatale |
| Tokens de sortie | 39 000 (une passe, non lotie) | **6 031** au total |
| Tokens d'entrée | 10 100 (par passe) | 3 100–3 900 (par lot) |
| Issues signalées | 645 (une passe) | 1–10 (par lot) |
| Sorties tronquées | « sauvées » → verdict faux | **refusées** puis rejouées (1 sur 13, retentée avec succès) |

Le journal `llm_calls` de la vérification : 12 lignes `ok`, 1 ligne `error`
(la troncature refusée, rejouée), `json_schema supporté = True` (aucun repli
nécessaire sur ce backend).

### 11.7 Tests

848 tests passent (821 avant, 27 ajoutés) ; `ruff` et `mypy --strict` propres.
**Re-vérifié le 21/10** : suite complète verte jusqu'à **919 tests** après la
seconde passe de correctifs — chiffre courant en §12.6.

| Fichier | Couverture |
|---|---|
| `tests/unit/test_output_mode.py` | construction `response_format`, repli `auto` (et sa mémorisation), absence de repli en mode strict, extraction multi-candidats, parité du schéma |
| `tests/unit/test_judge_guard.py` | garde-fou anti-boucle : dédoublonnage, plafond, conservation de la première description |
| `tests/unit/test_judge_batching.py` | lotissement (découpe, appels, agrégation), `slice_context`, refus de la sortie structurée tronquée, troncature acceptée en texte |
| `tests/unit/test_roles.py` | chargement/validation de `output_mode`, présence dans le `spec` |
| `tests/unit/test_batch.py` | parité du transport sur la voie batch |

### 11.8 Points ouverts — corrigés après le premier correctif

Un second passage a corrigé les points restés ouverts, **vérifiés sur le backend
réel** :

| Point | Correctif | Vérification |
|---|---|---|
| **F1** — le canal « risques » était mort (l'extracteur ne recevait pas les IDs de segment) | `prepass/map.py` préfixe chaque segment par `[segment_id]` ; le format entre dans la clé d'idempotence (`MAP_INPUT_VERSION`) ; les formes rendues avec le préfixe sont normalisées (`strip_segment_id_prefix`) | **3/3 notes de risque retenues** par `persist_risks` (avant : 0/3) ; les IDs sont réels (`w001.c0002.p00018`…) → l'escalade C2.2 et le juge renforcé redeviennent atteignables |
| **F3** — le juge notait l'axe `style` sans référentiel | le guide de style est isolé (`_block_style_guide`) et transmis au juge | le prompt du juge contient le guide de style |
| **F4** — l'analyse de scène devait produire un « alias exact » qu'elle ne voyait pas | le bloc « ENTITÉS PRÉSENTES » porte les alias (`— alias : …`) | alias présents dans le bloc |
| **F6** — le conseil tranchait les désaccords un par un (225 appels, 84 % de la sortie du projet) | arbitrage **par lots** de 15 (`CouncilBatchDecision`), chaque désaccord décrit par sa forme canonique, son type et la forme de la nomenclature (le conseil ne pouvait pas trancher sur un identifiant haché) | **3 désaccords en 1 appel**, 6 s, décisions argumentées ; désaccord sans décision → repli sur la proposition du relecteur |
| **F6 (suite)** — la trace de raisonnement du conseil **bouclait** (157 s, 8 192 tokens, JSON invalide — identique avant le lotissement) | `council.thinking: false` : arbitrer une forme cible n'est pas une tâche de raisonnement long | sans trace : 2,4 s, sortie valide |
| **F7** — le résumé d'arc n'entrait pas dans le `context_hash` | `ArcSummary` (ref, version, texte) ; la version entre dans l'empreinte | une correction du résumé d'arc change l'empreinte → les traductions de l'arc sont invalidées (invariant 6) |

**Reste ouvert (assumé, documenté) :**

- **F5** — le noyau de bible envoie 41 décisions sur 50 sans rapport avec la
  fenêtre. **Non corrigé, volontairement** : les 41 décisions absentes de la
  fenêtre sont le *filet de sécurité* de la terminologie (l'index d'alias rate
  des noms), et la duplication avec le bloc « entités présentes » ne porte que
  sur ~110 tokens. Conditionner le noyau à la fenêtre rendrait le préfixe
  dépendant de la fenêtre, au prix de la propriété de préfixe stable — pour un
  gain négligeable.
- **§7** — au moment de ce passage, le modèle écrivain (Nemotron 30B) ne se
  chargeait pas sur le backend (OOM) : choix d'équipement, pas défaut de code.
  **Depuis résolu** — voir la re-vérification en §7 et §12.2.

L'état complet (F1–F15, R0–R15) et les verdicts « à corriger / assumé /
sans objet » sont en **§12**.

## 12. Vérification en profondeur : état au code et au backend (21/10, second audit)

Chaque défaut F1–F15 et chaque recommandation R0–R15 a été revérifié **au code
source** (sites d'appel, prompts, `models.yaml`, clés d'idempotence) et, pour le
§7, **au backend réel** (sondes `GET /v1/models` et complétions), puis la suite
de tests a été rejouée. Ce qui suit remplace les mentions « reste ouvert »
antérieures.

### 12.1 Méthode

1. **Relecture code** de chaque site cité au §4 (`prepass`, `translation`,
   `qa`, `context`, `llm`, prompts) : présence réelle du correctif, pas
   seulement sa mention.
2. **Sondes backend réelles** (clé lue dans `.env`, jamais journalisée) :
   `GET /v1/models` ; complétion Nemotron simple ; complétion Nemotron avec
   `response_format: json_schema` (localisation du JSON : `content` vs
   `reasoning`) ; inspection de `usage` (F8).
3. **Suite de tests complète** + `ruff` + `mypy --strict`.

### 12.2 État point par point

| Point | État vérifié (21/10) | Preuve | Verdict |
|---|---|---|---|
| **F1** canal risques mort | **corrigé** | `prepass/map.py:_chapter_text` préfixe `[segment_id]` ; `MAP_INPUT_VERSION = 2` dans la clé ; `reduce.strip_segment_id_prefix` | acquis |
| **F2** contraintes absentes de la réparation | **corrigé (v4)** | `prompts/v4/translate-constraints.md` : fragment de contraintes partagé, inclus par `translate.md` **et** `repair.md` (`expand_constraints`, `translator.py`) — les deux prompts ne peuvent plus dériver | acquis |
| **F3** juge sans guide de style | **corrigé** | `qa/judge.build_judge_messages` : `context.style_guide` + résumé d'œuvre | acquis |
| **F4** alias absents de l'analyse de scène | **corrigé** | `assembler._block_entities` : `— alias : …` | acquis |
| **F5** noyau de bible top-50 global | **non corrigé, volontaire** | `CORE_DECISION_LIMIT = 50` inchangé | **assumé — ne pas corriger** |
| **F6** conseil un désaccord par appel | **corrigé** | `prepass/review.COUNCIL_CHUNK = 15`, `CouncilBatchDecision`, `council.thinking: false` | acquis |
| **F7** résumé d'arc hors `context_hash` | **corrigé** | `_context_hash` : `arc_summary` (ref, version) **+** `work_summary` (ref, version) | acquis |
| **F8** préfixe re-payé sans cache | **toujours d'actualité** | re-mesuré : `usage` = `{prompt_tokens, completion_tokens, total_tokens}`, sans `prompt_tokens_details` | **contrainte backend — ne pas « corriger »** |
| **F9** guide de style en repr Python | **corrigé** | `assembler._block_style_guide` : sections par champ, `register_by_scene` en lignes (`_style_field_lines`) — plus de repr de dict ; `CONTEXT_RENDER_VERSION = 2` dans l'empreinte (N3) | acquis |
| **F10** l'analyse de scène reçoit le guide de style | **corrigé** | `AssembledContext.scene_prefix` (résumé d'œuvre + noyau de bible, sans guide) utilisé par `scene.build_scene_messages` — ~1 370 tok retirés de l'appel scène (R12, couvre R14) | acquis |
| **F11** fenêtre du juge non bornée | **corrigé** | `qa/judge.JUDGE_BATCH_SIZE = 25`, `judge_batches`, `slice_context` | acquis |
| **F12** aucun plafond de sortie | **corrigé** | `max_token` sur tous les rôles (`models.yaml`) | acquis |
| **F13** transport `tools` incompatible | **corrigé** | `output_mode` par rôle, repli `auto` mémorisé, `output_mode` dans le `spec` (invalidation, invariant 6) | acquis |
| **F14** listes de sortie non bornées | **sans objet** | `strict_json_schema` n'émet toujours pas de `maxItems`, mais le backend l'ignore (§3.3 cas C) ; les bornes réelles sont R2 (lots) + R5 (`max_token`) | **ne pas corriger** |
| **F15** verdict faux silencieux | **corrigé** | `sanitize_judge_result` (dédoublonnage `(segment_id, category, severity)`, `MAX_ISSUES_PER_PASS = 200`) + refus des sorties structurées tronquées (`finish_reason = length`) | acquis |
| **§7 / R4** OOM du modèle écrivain | **résolu (équipement)** | `GET /v1/models` le sert ; sonde réelle : 640 ms, `stop` (§7) | **clos** |
| **R11** prose JSON dans les prompts | **corrigé (v4)** | forme JSON retirée de `prompts/v4/translate.md`, `repair.md`, `judge.md` et des messages code (`translator.build_translate_messages`, `repair.build_repair_messages`) — la contrainte « un objet par segment » reste, la forme non | acquis |

### 12.3 Nouveaux constats

**N1 — Nemotron (rôles `analyst` / `translator` / `reviewer` / `council`) livre
le JSON dans `reasoning`.** Mesuré : `response_format: json_schema` → `content`
vide, JSON complet dans `reasoning` (`{"translations": [...]}`),
`finish_reason=stop`. L'état actuel le couvre : `llm/adapter.py` (`message_candidates`,
`select_json_content`) tente `tool_calls` → `content` → `reasoning` et retient
le premier champ exploitable (§11.5). **Risque résiduel** : `max_tokens` inclut
la trace de raisonnement — un plafond trop bas fait partir le budget en
`reasoning` (mesuré avec `max_tokens=16` : `content` vide, `finish_reason=length`)
→ troncature refusée puis rejouée (§11.2). Comportement correct, mais les
plafonds des rôles Nemotron (§11.4) doivent rester au-dessus de la trace
mesurée.

**N2 — `prompt_version` est une chaîne de configuration, sans digest de
contenu.** `prompt_version = settings.prompts_version` entre dans
`_context_hash` et les clés d'idempotence, mais **le texte des prompts n'est pas
haché** : éditer `prompts/v3/*.md` en place ne ré-invalidae rien — les résultats
en cache restent servis (invariant 6). *Traité* : les correctifs de prompt
(R7, R11) sont livrés en **`prompts/v4`** avec `prompts_version = "v4"` — le
bump de version change les clés et re-traite (la voie prévue) ; v1–v3 restent
figés et intacts. Un digest de contenu par fichier resterait plus fin (par
prompt), mais la convention « tout changement de texte porte une version »
suffit à garantir l'invariant.

**N3 — le rendu des blocs du contexte n'était pas versionné.** `MAP_INPUT_VERSION`
couvre le format d'entrée du map, mais rien de tel n'existait pour le rendu
`_block_*` de l'assembler : corriger F9 (structure du guide de style) changeait
le prompt **sans** changer `context_hash` → mêmes résultats obsolètes servis.
*Traité* : `CONTEXT_RENDER_VERSION = 2` entre dans `_context_hash`
(`assembler.py`) — tout changement de rendu invalide et re-traite (invariant 6).

**N4 — la boucle de réparation relance un sweep complet du juge… mais le cache
déjà limite la facture aux lots touchés.** `translation/pipeline.py` (boucle
`while True`) re-exécute `judge_window` sur tout le chapitre après chaque ronde
de réparation, alors que la réparation ne touche que quelques segments.
Revérifié : la clé d'une passe inclut l'empreinte des traductions **du lot**
(`judge_key`, `qa/judge.py`) et la passerelle sert les clés en cache
(`find_llm_call`) — un lot inchangé ne re-paie **aucun appel LLM** au sweep
suivant. Le re-sweep complet ne coûte donc que les lots réellement modifiés,
sans code supplémentaire. *Vérifié par test* :
`test_rejudge_after_repair_reuses_cached_unchanged_batches` (réparation d'un
segment → 3 nouveaux appels pour le lot touché, 0 pour les autres).
Corrigé : l'estimation « ÷4 par code supplémentaire » était fausse — le cache
d'idempotence le fait déjà.

### 12.4 Ce qui devait être corrigé — implémenté (21/10, suite)

1. **R7 / F2** (P1, qualité) — **fait** : fragment de contraintes partagé
   `prompts/v4/translate-constraints.md` (termes de bible, matrice d'appel,
   balisage inline, guillemets droits, rythme, pas de note de traducteur),
   inclus par `translate.md` **et**
   `repair.md` via `__TRANSLATE_CONSTRAINTS__` (`expand_constraints`,
   `translator.py`) — un seul texte, donc plus de dérive possible entre les deux
   prompts. Les contraintes de sortie propres à chaque passe (« un objet par
   segment », « un objet par segment corrigé ») restent dans chaque prompt.
2. **R11** (P2) — **fait** : la description en prose de la forme JSON est
   retirée de `prompts/v4/translate.md`, `repair.md`, `judge.md` et des messages
   code (`translator.build_translate_messages`, `repair.build_repair_messages`)
   ; restent les contraintes sémantiques (un objet par segment, aucun omis) et
   « Réponds UNIQUEMENT avec le JSON ». Les marqueurs de rôle servant aux stubs
   de test (« traducteur littéraire », « correcteur bilingue », « Réparation
   ciblée », « Analyse de scène ») sont conservés.
3. **R13 / F9** (P2) — **fait** : `assembler._block_style_guide` rend le guide
   en sections (`voice` → « voix », `register_by_scene` → lignes
   `  - dialogue : …`, champs vides omis, champs inconnus en fin, ordre
   alphabétique déterministe) — plus de repr Python de dict. **Condition N3
   remplie** : `CONTEXT_RENDER_VERSION = 2` entre dans `_context_hash` (comme
   `MAP_INPUT_VERSION` pour le map) — un changement de rendu invalide et
   re-traite (invariant 6).
4. **R12 / F10** (P2) — **fait** : `AssembledContext.scene_prefix` (résumé
   d'œuvre + noyau de bible, **sans** guide de style) alimente
   `scene.build_scene_messages` — ~1 370 tok retirés de l'appel scène (−15 %).
   R14 est couvert : le préfixe-scène et le préfixe-traduction sont deux
   compositions distinctes des mêmes blocs (`_block_scene_prefix` /
   `_block_prefix`).
5. **R15** (P2) — **fait** : `style_guide.sample_chapters` — échantillon
   stratifié par registre dominant, réparti dans chaque strate (début, milieu,
   fin), plafonné à 12 extraits (contre les 3 premiers chapitres) et
   déterministe. `STYLE_INPUT_VERSION = 2` entre dans les clés d'idempotence du
   guide (le prompt étant construit en code, comme `FOLD_PROMPT_VERSION`).
6. **N4** (P2) — **sans objet (vérifié)** : le cache d'idempotence borne déjà le
   re-sweep aux lots touchés (§12.3) — test ajouté, aucun code en plus.

**Non corrigé, volontairement** : F5/R8 (assumé, §11.8), F14 (sans objet), F8
(contrainte backend) — §12.5.

### 12.5 Ce qu'il ne faut pas (re)corriger

- **F5** — assumé : le top-50 global est le filet de sécurité de la
  terminologie ; le conditionner à la fenêtre casserait la propriété de préfixe
  stable pour ~110 tokens de gain (§11.8).
- **F14** — sans objet : `maxItems` est ignoré par le backend (mesuré, §3.3) ;
  les bornes réelles sont déjà en place (R2 + R5).
- **F8** — contrainte de backend : tant que `usage` ne porte pas
  `prompt_tokens_details`, le caching de préfixe est inutilisable **et**
  invérifiable ; ne pas ajouter de complexité pour le simuler.
- **§7 / R4** — résolu par l'équipement ; configuration déclarée et
  configuration servie réalignées (vérifié au backend).

### 12.6 Validation (21/10)

| Mesure | Résultat |
|---|---|
| `pytest tests` | **921 passés, 1 ignoré** (dont 19 tests des correctifs : `test_prompt_v4`, `test_context_render`, `test_style_guide`, cache du re-judge, clé de scène) |
| `ruff check src tests scripts` | propre |
| `mypy --strict src` | propre (123 fichiers) |
| Sondes backend | Nemotron servi (640 ms, `stop`) ; `json_schema` valide via `reasoning` (N1) ; `usage` sans `prompt_tokens_details` (F8) |
| Invalidations | bump `prompts_version = "v4"` (clés re-calculées, v1–v3 figés) ; `CONTEXT_RENDER_VERSION = 2` dans l'empreinte ; `STYLE_INPUT_VERSION = 2` dans les clés du guide |

## Annexe A — Reproduction des mesures

Deux bancs sont **versionnés** :

```bash
# §3.1–3.2 : effet du schéma sur la latence (A=strict, B=simplifié, C=json_object)
python scripts/bench_llm_schema.py --model gemma-4-26b-a4b-it --segments 5 --reps 3

# §3.3 : reproduction du plantage du juge et validation du correctif R0
python scripts/bench_judge_output.py --model lfm2.5-8b-a1b --segments 10
#   --cases ABE  (A = tools sans plafond : ~10 min avant le 500)
```

Les deux lisent `.env` pour l'URL et la clé, ne les journalisent jamais, et
rejouent la requête réelle du projet (prompt v3 + schéma `strict_json_schema`).

Les trois autres mesures, faites hors dépôt et reproductibles à la main :

1. `strict_json_schema(model)` → `json.dumps` → `tiktoken(cl100k_base)` pour le
   catalogue du §2.
2. Contexte réel : `persist.load_work` + `load_bible` → `assemble_context` →
   `scene_mod.build_scene_messages` / `tr_mod.build_translate_messages` /
   `judge_mod.build_judge_messages` → corps JSON identique à
   `llm/gateway.py:_call_model` → tokenisation.
3. Rejeu du reduce : lecture des artefacts `extractor` (41 fichiers) →
   `_collect_mentions` → `group_by_form` → `merge_groups` → alias produits →
   recherche verbatim dans le corpus.

## Annexe B — Ce que le juge a réellement produit (mesure)

Un appel de juge mesuré sur le chapitre 2 :

```
judge #223   input 4 527   output 22 331   latency 497 754 ms
```

et un appel de conseil :

```
council #259   input 540   output 11 290   latency 357 808 ms
```

Le conseil seul explique **84 % des tokens de sortie du projet** (275 appels) ;
le juge, à lui seul, a dépensé 22 331 tokens de sortie sur un seul appel de
498 s. **Aucun des deux n'a à voir avec la complexité des schémas JSON.**
