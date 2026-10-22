# Checklist d'avancement — translation-factory

Suivi opérationnel du projet, jalons M0–M6 (voir `docs/architecture.md` §18 et `docs/implementation-plan.md` §10).
Convention : `- [ ]` à faire · `- [x]` fait · `- [~]` en cours · `- [!]` bloqué (ajouter la raison).
À mettre à jour à chaque étape terminée, avec la date.

## Infrastructure (transversal)

- [x] `pyproject.toml` + `uv.lock` (Python 3.12, mypy strict, ruff, pytest) — 15/10
- [x] `docker-compose.yml` : temporal, temporal-ui, postgres, worker, cli — 15/10 (service litellm retiré en W5 : aucun hébergement LLM, endpoint distant via la conf)
- [x] `.env.example` (secrets hors dépôt) — 15/10
- [x] SQLite en dev (zéro config, `ensure_schema` auto) — 16/10 (`.env` → `sqlite+aiosqlite:///./factory.db`)
- [x] `scripts/temporal.ps1` (start / stop / status / worker) — 16/10
- [x] `models.yaml` (rôles extractor/analyst/translator/judge/council + fallback) — 15/10 ; gestion du raisonnement par rôle (`thinking`/`reasoning_effort` low/mid/high/xhigh, bascule `metadata.enable_thinking` par requête, effort envoyé seulement s'il est posé sinon niveau par défaut du backend, identifiant effectif dans les clés — invariant 6) — 16/10 ; `max_token` optionnel par rôle (entier > 0, champ `max_tokens` de la requête, absent du rôle et de l'appel → aucun plafond envoyé) — 16/10
- [x] **Points ouverts du rapport corrigés** (`docs/rapport-schemas-et-contexte-llm.md` §11.8) — **F1** le canal « risques » était mort : l'extracteur ne recevait pas les IDs de segment, le modèle inventait des `seg-1` et `persist_risks` rejetait **toutes** les notes (`segment_risks` = 0 en base) ; les segments sont désormais préfixés par `[segment_id]` (format versionné dans la clé d'idempotence), les formes rendues avec le préfixe sont normalisées — mesuré : **3/3 notes retenues** (avant 0/3) → l'escalade d'effort C2.2 et le juge renforcé redeviennent atteignables. **F3** le guide de style est isolé et transmis au juge (il note l'axe `style` de la grille MQM sans référentiel). **F4** le bloc « ENTITÉS PRÉSENTES » porte les alias (l'analyse de scène doit produire un « alias exact » qu'elle ne voyait pas). **F6** le conseil arbitre les désaccords **par lots** de 15 au lieu d'un par désaccord (225 appels, 84 % de la sortie du projet) et sa trace de raisonnement est désactivée : elle **bouclait** (157 s, 8 192 tokens, JSON invalide — avant comme après le lotissement). **F7** le résumé d'arc entre dans le `context_hash` (invariant 6). — 21/10
- [x] **Transport de la sortie structurée par rôle** (`output_mode: tool_call|json_schema|auto` dans `models.yaml`) : la passerelle envoyait toujours `tools` + `tool_choice`, or le modèle juge (`lfm2.5-8b-a1b`) ne produit pas de *tool call* — il écrit l'appel en texte, boucle sans s'arrêter et sature le contexte du backend (« Context size has been exceeded », plantage mesuré). Les deux transports portent le **même schéma strict** ; `auto` tente `response_format: json_schema` et se replie sur le function calling si le backend refuse le champ. Le mode entre dans le `spec` du rôle (invariant 6) ; le repli automatique est une dégradation de livraison (hors `spec`). Sortie structurée **tronquée** (`finish_reason: length`) désormais **refusée** — la « sauver » produisait un verdict faux silencieusement accepté. Fenêtre de juge **lotie** (25 segments) : la sortie croît linéairement avec la fenêtre (39 000 tokens / 645 issues mesurés sur 88 segments) et le décodeur ignore `maxItems`/`maxLength` — la seule borne est la taille de la fenêtre. Garde-fou anti-boucle sur la sortie du juge. `max_token` posé sur tous les rôles de production — 21/10 (`docs/rapport-schemas-et-contexte-llm.md` §3.3, §11)
- [x] **Seconde passe de correctifs du rapport** (`docs/rapport-schemas-et-contexte-llm.md` §12) — 21/10 : **F2/R7** la réparation ne portait pas les contraintes de traduction (elle réintroduisait balisage perdu et guillemets typographiques) : fragment `prompts/v4/translate-constraints.md` **partagé** par `translate.md` et `repair.md` (`__TRANSLATE_CONSTRAINTS__`, `expand_constraints`). **R11** la prose décrivant la forme JSON retirée des prompts et messages servis avec un schéma (écho du schéma dans les champs de sortie). **F9/R13** le guide de style n'est plus injecté en repr Python (`register_by_scene` en lignes) et **F10/R12** l'analyse de scène reçoit un préfixe-scène sans guide de style (−1 370 tok). Les correctifs de prompts sont livrés en **`prompts/v4`** (bump `prompts_version` : v1–v3 figés, invalidation propre — invariant 6) ; `CONTEXT_RENDER_VERSION = 2` entre dans le `context_hash` et `STYLE_INPUT_VERSION = 2` dans les clés du guide de style (rendus construits en code). **R15** échantillon du guide stratifié par registre et réparti sur l'œuvre (12 extraits, déterministe, au lieu des 3 premiers chapitres). **N4** vérifié sans objet : le cache d'idempotence (clé par lot sur l'empreinte des traductions du lot) borne déjà le re-jugeage post-réparation aux lots touchés (testé). 921 tests verts, `ruff` et `mypy --strict` propres — revue : les règles terminologie/matrice d'appel ont rejoint le fragment partagé (plus aucune contrainte de traduction dupliquée hors fragment) et l'analyse de scène porte sa propre empreinte `scene_hash` (sans guide de style ni modèle traducteur) : une retouche de guide ne re-paie plus l'analyse de scène
- [x] Plafond de requêtes concurrentes vers le backend LLM (`FACTORY_LLM_MAX_CONCURRENCY`, 0 = illimité) : file FIFO par sémaphore dans la passerelle, partagée par toutes les passerelles du worker (construites par activité) — 16/10
- [x] **Parallélisme des appels LLM indépendants** (`docs/rapport-parallelisation-llm.md`) : le plafond ci-dessus ne créait pas de concurrence — les boucles de revue, réduction, résumés, juge et banc étaient séquentielles (une seule requête en vol). Fan-out borné partout (`factory/llm/parallel.py`, session DB par unité) : lots du juge + désaccords du conseil, validations de variantes/types, pliages d'arcs et de lots, passes du juge MQM (÷3 à ÷10 sur la QA de fenêtre), sondes de contamination, arcs de `run_translation` + **stabilisation M4** (point fixe : un re-run multi-arcs ne re-traduit plus rien), vagues de `retranslate_segments`. Nouveau `FACTORY_LLM_PHASE_CONCURRENCY` (défaut 4, `Settings.llm_phase_concurrency`) distinct du plafond : l'un plafonne, l'autre lance. Correctifs révélés : journaux `llm_calls` non commités (passes du juge, sondes) et deadlock SQLite (transaction d'écriture tenue pendant les fan-out → commits aux frontières d'étape) ; sursignature des traductions d'un contexte précédent (une seule ligne finale par segment, invariant 9) ; pool de connexions dimensionné pour les fan-out (`db.engine`) — 20/10 (revue du commit : EOL de `docker-compose.yml` restauré, reprise multi-arcs testée, doc budget de sessions)
- [x] Timeout d'appel LLM configurable (`FACTORY_LLM_TIMEOUT`, défaut 600 s, connexion 10 s) : borne read/write/pool des clients httpx (voie synchrone + Batch API), remplaçant le 120 s implicite qui coupait toute génération longue ; borne d'activité de traduction portée à 20 min pour cohérence (levier de transport, n'invalide aucune clé — invariant 6) — 16/10
- [x] Correction du drapeau Batch API : `batch_enabled` n'écoutait que `FACTORY_BATCH_ENABLED` (jamais documenté) — `FACTORY_BATCH=1` posé dans `.env` était ignoré silencieusement ; `validation_alias="FACTORY_BATCH"` + `populate_by_name` — 16/10
- [x] `prompts/v1/` versionnés (extract.json, scene.md, translate.md, judge.md, repair.md) — 15/10
- [x] `src/factory/config.py` (pydantic-settings) — 15/10
- [x] Pipeline de test local (unit / contract / integration) exécuté en vert — 15/10 (59 tests ; contract : à venir avec la passerelle M2)
- [ ] Sauvegarde : `pg_dump` planifié + test de restauration

## M0 — Ingestion et schéma de base de données

- [x] Migrations Alembic : `works`, `arcs`, `chapters`, `segments` — 15/10
- [x] `ingestion/parser.py` : TXT et EPUB — 15/10
- [x] `ingestion/parser.py` : durcissement EPUB réel — documents ordonnés par le spine > TOC > manifeste (document nav/ncx exclu), texte extrait par BeautifulSoup + lxml avec jetons `<i>/<b>/<br/>` équilibrés ligne par ligne, langue source résolue depuis `DC:language` (garantie par comparaison au script réel du texte, un hanzi résiduel ne détourne plus le profil), fusion des fragments adjacents d'un chapitre scindé (splits Calibre) — 16/10
- [x] `ingestion/pipeline.py` : la langue source vient du parser (`ParsedWork.language` : métadonnée EPUB + garde-fou, détection par script pour le TXT) — plus de re-détection en aval, qui contournerait le garde-fou — 16/10
- [x] `ingestion/normalizer.py` : Unicode NFC, OpenCC (traditionnel→simplifié), ponctuation pleine largeur — 15/10
- [x] `ingestion/cleaner.py` : pubs, filigranes, liens, votes, notes d'auteur → `author_notes` — 15/10
- [x] `ingestion/segmenter.py` : IR, IDs stables `w{œuvre}.c{chapitre}.p{index}`, `source_hash`, `type`, jetons inline — 15/10
- [x] Vérification d'équilibre du balisage inline à la sortie — 15/10
- [x] `ingestion/arcs.py` : découpage 50–100 chapitres (frontières naturelles d'abord) — 15/10
- [x] `ingestion/report.py` : rapport d'anomalies (doublons, trous, tronqué, fusionné) — 15/10
- [x] Arrêt du pipeline sur un trou de numérotation (test) — 15/10
- [x] **Plan ingestion TXT multilingue** (`docs/plan-ingestion-txt.md`) — 19/10 :
      - `ingestion/encoding.py` : décodage déterministe (BOM → UTF-8 strict →
        charset-normalizer (whitelist) + échelle de repli multi-octet strict /
        mono-octet, score cohérence + famille de script + préférence fixe,
        gate de plausibilité, `IngestionError` sur octets indéchifbrables) ;
      - `parser.py` : replis **jamais 0 chapitre** (patterns de profil →
        heuristique de titres agnostique du script → chapitre unique),
        préambule conservé (préfixé au premier chapitre), `--chapter-regex`
        (échappatoire, groupes numéro/titre) ;
      - `languages.py` : chiffres pleine largeur/romains, patterns latins
        élargis, `front_rules` (Prologue/序章…), `other` agnostique en primaire ;
      - `report.py` : œuvre vide = fatal (pas de succès à zéros), diagnostic
        `encoding`/`fallback`/`renumbered`/`warnings` affiché CLI + webui ;
      - 24 tests (encoding round-trips multilingues, replis, préambule,
        heuristique ru/ar/romains, webui upload GB18030/one-shot/déchets).
      Note de validation : 710 tests verts (1 skip), mypy strict, ruff et build
      webui (`tsc`) clean.
- [x] **Import EPUB : codes de langue locaux + jamais 0 chapitre** (21/10) : un EPUB anglais déclaré `en_US` (Calibre) était classé **`zh-s`** et importait 0 chapitre (« aucun texte extrait — encodage indéchiffrable ») alors que le texte était là : le code `en_US` (souligné) était méconnu (`split("-")` sur un code à souligné), la détection par script reprenait la main, et **un seul hanzi** dans le récit (« 回 », glyphe cité — 1 hanzi pour 39 687 lettres latines) suffisait à choisir le profil chinois, dont aucune règle ne reconnaît « Chapter N ».
      - `languages.py` `normalize_language_code()` : `en_US`/`en-GB`/`eng`/`zh-Hans`/`zh-CN` ramenés aux clés de profil (`en`, `fr`, `zh-s`, `zh-t`…) — appliqué dans `get_profile` (métadonnées EPUB, `--source-lang`, saisie webui) ;
      - `detect_source_language()` : le script **dominant** décide, jamais le premier trouvé (le hanzi isolé ne fait plus une œuvre chinoise) ;
      - `parse_epub()` : la cascade de replis « **jamais 0 chapitre** » (E2) s'applique enfin à l'EPUB comme au TXT — heuristique de titres, puis repli structurel **un document = un chapitre** (`fallback="document-chapters"`) : un EPUB aux titres méconnus rend ses chapitres au lieu d'une œuvre vide.
      Validé sur le fichier réel (« Forty Millenniums of Cultivation CH 1-500.epub ») : langue `en`, 500 chapitres, 41 080 segments, 0 trou, 0 doublon.
- [x] **E8 v1.1 — assistant LLM « proposant de règle »** (périmètre figé 19/10, implémenté 19/10) :
      `ingestion/chapter_rules.py` — grammaire **autorisée** avec parser maison →
      AST → rendu canonique (sûreté d'exécution : whitelist, bornes, matching
      par ligne ; numéraux non latins par classes explicites — romains, CJK,
      pleine largeur, arabes orientaux, tests par script) ; validation
      mécanique à **codes de rejet typés** (PATTERN_*, TOO_FEW_MATCHES,
      UNREADABLE_NUMBER, NON_CONTIGUOUS_NUMBERS, BODY_LINE_MATCH,
      CLUSTERED_MATCHES, TOC_SUSPECTED ; avertissements LENGTH_OUTLIER,
      E2_DIVERGENCE) + aperçu **exposé CLI + webui** (coupures avec longueurs,
      **candidats non couverts** = faux négatifs potentiels, trous, chapitres
      longs) ; `ingestion/suggest.py` —
      payload E8.1 structuré (clusters, candidats contextualisés **répartis**
      sur tout le fichier, négatifs
      adverses : TOC/séparateurs/dialogues/numéros de page), prompt durci
      anti-injection (données non fiables délimitées), ruleset + provenance
      (`schema_version`, prompt/modèle, `preprocess_version`, digest source),
      cache par digest du contexte **et du prompt**, `schema_version` hors v1 =
      réponse non exploitable ; CLI `suggest-chapter-rules` (`--dry-run` avec
      aperçu du repli E2, `--output
      ruleset.json`), endpoint + aperçu webui, rôle `chapter_rule_generator`.
      Règle batch : jamais de règle suggérée fraîche sans humain (ruleset
      stocké, `--chapter-regex`, ou E2). Corpus doré multilingue + négatifs
      adverses (dont renumérotation par volume — codée NON_CONTIGUOUS_NUMBERS,
      jamais TOC_SUSPECTED), métrique de gain E8/E2 ; seuils de la v2 **fixés
      avant mesure**
      (gain < 15 pts ou rejet > 40 % → un aller-retour, sans reviewer).
      Limitation documentée : titres sur deux lignes = dette sur la métadonnée
      `Chapter.title` (aucune perte de contenu), renvoi vers la décision IR.
      Note de validation : 750 tests verts (1 skip), mypy strict, ruff et build
      webui (`tsc`) clean.
- [x] **Critère** : 3 œuvres ingérées sans perte, tests d'alignement verts — 15/10 (test d'intégration : 3 œuvres, alignement segment↔source exact)
- [x] **Correctif générique « couches de titres »** (19/10, après diagnostic d'un
      roman à volumes — w005, gb18030, 3 269 chapitres) : les en-têtes de volume
      (`第N卷`/`第N巻`/`Partie|Livre|Tome|Part|Book|Volume N`) quittent la
      numérotation pour la couche `volume_rules` du profil (frontière d'arc nommée
      via `volume_starts` → `split_arcs` ; repli `fallback="volume-headings"` si
      l'œuvre est numérotée par volumes seuls) ; garde lexicale `回(?!合)`
      (回合 = manche, pas un chapitre) ; garde de titre `title_start_ok` partagée
      parser/validation E8 (pas de ponctuation de continuation de phrase en tête
      de titre — les phrases citant un titre ne sont plus des chapitres).
      Invariants tenus : numérotation contiguë et unique, aucun contenu supprimé
      (les lignes de volume restent dans le texte), décisions linguistiques
      validées par corpus — aucun réglage calé sur un livre. Le rapport fatal
      (doublons/trous) reste le filet pour les causes inconnues.
      Durcissement après revue (19/10) : un marqueur de volume n'ouvre un
      chapitre que s'il le précède sans texte (les annonces « 第四卷预告： » et
      notes de fin « 第一卷终 » restent du corps), doit avoir un contenu de ligne
      de titre (pas de phrase de corps type « Part 2 of him wanted to leave. »)
      et ne nomme l'arc que si son titre est un intitulé plausible ; la sonde de
      tête de titre consomme une run de séparateurs (« 第三章：归来 » ne perd pas
      son chapitre avec une règle sans séparateurs) ; `parse_epub` trace
      `fallback` en provenance ; `_model_family` départage `qwen3.6-35b-a3b` de
      `unsloth/qwen3.8-27b` (invariant 5) ; l'arc 1 est nommable.
      Note de validation : 766 tests verts (1 skip), mypy strict et ruff clean.

## M1 — Pré-passe et bible (100 chapitres)

- [x] Migrations : `entities`, `aliases`, `term_decisions`, `character_facts`, `address_matrix`, `style_guide`, `summaries` — 15/10 (`0002_m1_bible.py`, 7 tables)
- [x] `prepass/map.py` : extraction structurée par chapitre (JSON schema), parallélisé — 15/10
- [x] Éligibilité API Batch des appels d'extraction (drapeau) — 16/10 (`llm/batch.py` `BatchClient` + `map_work_batch` branchés sur `batch_enabled` ; idempotent, journalisé `llm_calls`, pas de résultat partiel silencieux)
- [x] `prepass/reduce.py` : résolution d'entités (règles + validation LLM des ambigus) — 15/10
- [x] Fréquences et première apparition par entité — 15/10
- [x] `prepass/nomenclature.py` : décisions par ordre de fréquence, règles par défaut — 15/10
- [x] `prepass/style_guide.py` : voix, temps, registre, chengyu, poésie, messages système — 15/10
- [x] `prepass/review.py` : contrôle croisé (2e famille) des 200 décisions + collisions — 15/10
- [x] Appel `council` pour trancher les désaccords — 15/10
- [x] Gel de la bible v0 (version + manifeste) — 15/10
- [x] **Critère** : collisions résolues, décisions justifiées — 15/10 (smoke test 2 ch. : 0 collisions résiduelles, décisions justifiées)
- [x] Diagnosabilité du map : l'erreur consolidée porte la cause racine (causes distinctes + effectif + étiquette témoin) et les tentatives échouées restent journalisées `llm_calls` malgré l'échec d'un chapitre (invariant 9 — le rollback de la session dédiée effaçait les lignes `error`) — 19/10 (`prepass/map.py`, `tests/unit/test_map_failures.py`, `tests/integration/test_prepass_pipeline.py`)
- [x] Message du map allégé : le schéma JSON n'est plus inliné dans le prompt utilisateur (contrat porté par le tool `extractor_output` via function calling) — ~1k tokens de préfixe en moins par chapitre, latence −20/25 %, et suppression d'une dérive JSON (écho du schéma dans les champs de sortie) rencontrée sur chapitre long — 19/10 (A/B validé sur LLM réel, 3 chapitres w001 : validité `ChapterExtraction` préservée puis améliorée, 8/9 vs 3/7 runs ; `load_extract_schema` retiré, `prompts/*/extract.json` reste le contrat documenté)
- [x] Même retrait de doublon sur les 3 autres appels à schéma inliné — `style_guide.build_style_messages` (`analyst`/`StyleGuideContent`), `review._judge` (`judge`/`ReviewResult`), `review._council` (`council`/`CouncilDecision`) : le schéma n'est plus que dans le tool, −88/174 tokens de préfixe par appel (`_council` ×N désaccords) et suppression du même risque d'écho JSON — 19/10 (smoke live sur qwen3.8-27b thinking : 3/3 sorties valides `StyleGuideContent`/`ReviewResult`/`CouncilDecision`)
- [x] **Incident troncature (w009)** : le pliage final de l'arc 5 de la pré-passe w009 (500 ch.) échoue — la trace de raisonnement de l'`analyst` part en boucle de répétition (80 840 caractères) et atteint le plafond `max_tokens` (16 384), la sortie structurée est refusée (invariant 4) et **rejouée à l'identique** (température 0 = déterministe) : 2 tentatives, 90 s chacune, pré-passe en échec — 21/10
- [x] Rôle `summarizer` dédié au pliage (`models.yaml`, thinking: false) : la synthèse n'a pas besoin de trace de raisonnement, et la trace est le vecteur mesuré des boucles de génération (même pathologie que le rôle `council` : sans trace, 1,7 s/154 tokens au lieu de 90 s/16 384 tokens) — 21/10
- [x] Pliage borné + réparé (`prepass/summaries.py`) : budget de sortie annoncé dans le prompt (`MAX_SUMMARY_CHARS`), garde-fou déterministe `bound_summary` (coupe sur une fin de phrase), réparation par appel distinct (budget resserré, clé d'idempotence propre — invariant 6) ; la dégradation (`degraded_folds`) compte dans le bilan du job (invariant 9) — 21/10
- [x] Troncature typée + preuve conservée (`llm/gateway.py` `LlmTruncatedError`) : la troncature est un échec **déterministe** — la passerelle ne la rejoue plus à l'identique, elle passe au modèle de repli du rôle puis remonte typée à l'appelant (`complete_resilient`) pour une **réparation** ; l'usage réel et la sortie brute sont archivés avec la ligne `error` (invariant 9) — 21/10
- [x] Réparation étendue aux **sorties inexploitables sans JSON** (21/10, mesuré sur w009) : l'`analyst` répond parfois en prose (« Oui, il s'agit de la même entité… ») au lieu du JSON — la réponse est servie mais inutilisable, et le job mourait sur `aucun JSON exploitable`. `LlmResponseError` remonte désormais typée (le message garde le rôle et les modèles tentés) et `complete_resilient` la répare par un appel différent (pensée coupée), comme une troncature — 21/10
- [x] Repli « sans trace de raisonnement » sur les appels `analyst` (scène, validation d'alias, types, guide de style) : bascule de pensée par appel (`gateway.complete(thinking=)`) + `without_thinking(spec)` — un appel différent, donc sa propre clé d'idempotence (invariant 6) — 21/10

> **Validation (15/10)** : smoke test LLM réel (`unsloth/qwen3.8-27b`, modèle du `.env`) sur 2 chapitres — pipeline complet map→reduce→nomenclature→style→review→gel : 8 entités, 14 décisions (v1 nomenclature + v2 council), 0 collisions résiduelles, bible v1 gelée. Le run à l'échelle 100 chapitres reste à faire (dépend d'une œuvre réelle de 100 ch.).
>
> **API Batch (16/10)** : `llm/batch.py` (`BatchClient`) implémente l'aller-retour complet du Batch API OpenAI-compatible (upload JSONL → batch → polling → téléchargement), transport injectable. Le map du pré-passe bascule sur le lot quand `batch_enabled` (`map_work_batch`) : idempotent (clés déjà `ok` non re-soumises), chaque succès journalisé en `llm_calls` + payload archivé (invariant 9), pas de résultat partiel silencieux (échecs remontés via `BatchError`, reprise ne re-soumet que les échecs). Refacto `gateway.py` : `parse_content` / `parse_usage` / `log_llm_call` factorisés (partagés synchrone/batch), `estimate_cost(batch=)` applique la remise ×0.5. 8 unitaires + 2 intégration verts.

## M2 — Traduction, QA et métriques (100 chapitres)

- [x] Migrations : `segment_terms`, `translations`, `qa_results`, `llm_calls`, `runs` — 15/10 (`0003_m2_translation.py`, 5 tables)
- [x] `context/alias_index.py` : Aho-Corasick sur la table d'alias — 15/10
- [x] `context/assembler.py` : préfixe stable + bloc d'arc + entités + continuité + fenêtre — 15/10
- [x] Calcul du `context_hash` (blocs 3–5 + version de prompt + config de rôle) — 15/10 (sur IDs/versions uniquement, invariant 1)
- [x] `translation/scene.py` : analyse de scène (locuteurs, registre, implicites, risques) — 15/10
- [x] `translation/translator.py` : sortie `[{id, fr}]`, raisonnement, température basse — 15/10
- [x] `llm/gateway.py` + `llm/adapter.py` : OpenAI-compatible, cache, raisonnement, repli — 15/10 (adapter : `normalize_message` + `extract_json` ; raisonnement piloté par rôle depuis models.yaml : `thinking`/`reasoning_effort`, voie synchrone et batch identiques — 16/10)
- [x] `llm/budget.py` : plafond de budget, pause à 90 %, arrêt à 100 % — 15/10 (`status()` ; signaux Temporal en M3)
- [x] `qa/deterministic.py` : alignement, balisage, CJK résiduel, ratio, nombres, noms, boucles, ponctuation, tu/vous — 15/10
- [x] `qa/judge.py` : grille MQM localisée + sévérité + score de confiance (famille ≠ traducteur) — 15/10
- [x] `qa/routing.py` : accepted / flagged / réparation ciblée (max 2 tentatives) — 15/10
- [x] `translation/repair.py` : réparation ciblée (segments fautifs uniquement) — 15/10
- [x] Journalisation `llm_calls` complète (tokens, coût, latence, payload) — 15/10
- [x] Banc d'essai interne (10–20 extraits stratifiés) — 15/10 (`evaluation/bench.py`, CLI `bench`)
- [ ] **Critère** : banc d'essai passé, coût et durée extrapolés (pilote 100 chapitres)

> **Validation (15/10)** : 159 tests verts, dont l'intégration pipeline complet ingest→pré-passe→traduction (LLM stub) : traductions persistées, terme de bible respecté (contrôle `names`), QA déterministe + juge enregistrée, idempotence du re-run (pas de doublon). mypy strict et ruff clean. Le run à l'échelle 100 chapitres (pilote de coût) reste à faire (dépend d'une œuvre réelle de 100 ch.).

## M3 — Orchestration durable, idempotence, reprise

- [x] `temporal/book_workflow.py` : séquence des arcs, `continue-as-new` — 16/10
- [x] `temporal/arc_workflow.py` : enfant, parallélisme borné — 16/10
- [x] `temporal/chapter_workflow.py` : enfant, scènes séquentielles — 16/10
- [x] Activités idempotentes : clé d'idempotence consultée avant tout appel LLM — 16/10
- [x] Retries avec backoff, timeouts par activité — 16/10
- [x] Reprise après crash du worker / du conteneur (sans perte ni doublon) — 16/10
- [x] Plafond de budget branché sur les signaux Temporal — 16/10
- [x] **Critère** : test de coupure en plein run sans doublon — 16/10 (5 tests d'intégration verts : pipeline complet, continue-as-new, idempotence retry, crash recovery, budget stop)

## M4 — Parallélisme par arc, audit, invalidation

- [x] Concurrence `N` arcs simultanés (configurable) — 16/10 (hérité M3, `arc_concurrency`)
- [x] Continuité initiale d'un arc : résumé de pré-passe + dernier paragraphe du source — 16/10 (`_last_translated` fallback source)
- [x] Passe de couture : retraduction des 2–3 premiers chapitres de chaque arc — 16/10 (`seam_activity`, `seam_chapters` param)
- [x] `audit/arc_audit.py` : variantes de terme, noms divergents, tu/vous, nouvelles entités, dérive de style — 16/10 (dérive de style : à venir, nécessite LLM)
- [x] `audit/invalidation.py` : recalcul `context_hash`, marquage `stale`, file priorisée — 16/10
- [ ] **Critère** : run complet sur une œuvre de 500+ chapitres

> **Validation (16/10)** : 179 tests verts (11 unit M4 + 4 intégration M4 + 164 M0–M3). mypy strict et ruff clean. La couture est idempotente (testée) ; l'invalidation par changement de bible est testée (marquage stale + file). Le run 1 000+ chapitres reste à faire (dépend d'une œuvre réelle).

## M5 — Export EPUB et typographie française

- [x] `export/typography.py` : guillemets « » (espaces insécables), imbriqués “ ”, conversion des citations chinoises — 16/10
- [x] Espace insécable avant `:`, fine insécable avant `; ! ? »` — 16/10
- [x] Suspensions, tirets, apostrophes typographiques, nombres/ordinaux, casse des titres — 16/10
- [x] `export/epub.py` : reconstruction EPUB (métadonnées, TOC, balisage préservé) — 16/10 (1 fichier XHTML + entrée TOC par chapitre)
- [x] Glossaire optionnel en annexe — 16/10 (`--no-glossary` pour l'exclure)
- [x] JSONL bilingue d'alignement — 16/10 (un objet par segment traduit, zh↔fr nets)
- [x] **Critère** : EPUB valide, suite de tests typographiques verte — 16/10 (3 intégration + 17 unitaires typographie)

> **Validation (16/10)** : typographie française déterministe et idempotente (guillemets imbriqués, espaces insécables, apostrophes U+2019, tirets, suspensions, nombres/ordinaux, casse des titres). EPUB reconstruit depuis l'IR via `ebooklib` (métadonnées `fr`, TOC par chapitre, balisage inline `<i>/<b>/<br/>` préservé, glossaire bible zh→fr) + JSONL bilingue. Activité Temporal `export_activity` enregistrée (non branchée au BookWorkflow : reconstruction post-run) ; CLI `translate-factory export <work_id>`. L'export est idempotent (testé). mypy strict et ruff clean.

## M6 — Protocole de comparaison humaine

- [ ] Manifeste de run complet (modèles, prompts, bible, config, commit Git)
- [ ] Conservation des brouillons (traduction initiale, réparations, finale) pour ablations
- [ ] Échantillonnage stratifié (dialogues, action, poésie, lore dense, humour)
- [ ] Relecture en aveugle, grille MQM commune humain/machine
- [ ] Accord inter-annotateurs mesuré, tests statistiques sur les écarts
- [ ] Œuvre témoin peu diffusée (contamination) + enregistrement du degré de notoriété
- [ ] **Critère** : jeu d'évaluation prêt

## M7 — Web UI (plan : `docs/plan-webui.md`)

### W1 — Socle API + authentification

- [x] Migration `0008_webui.py` : `users`, `sessions`, `jobs`, `audit_log` (numérotée 0008 : les révisions 0005–0007 existaient déjà) — 18/10
- [x] `factory/web/` : app FastAPI — sessions serveur révocables (argon2, jetons hachés SHA-256, cookies HttpOnly/SameSite=Lax/Secure), CSRF double-submit lié à la session, en-têtes de sécurité, journal `audit_log` sur toute mutation — 18/10
- [x] Seed `admin`/`admin` au premier démarrage (`must_change_password` → avertissement + formulaire de changement) ; rôles `admin`/`editor`/`reader` (matrice §5 du plan) — 18/10
- [x] Routes : `login`/`logout`/`me`/`password` (rotation des sessions à tout changement), CRUD comptes [admin], révocation de sessions, journal d'audit — 18/10
- [x] Front React/TS/Vite + TanStack Query + Tailwind (`webui/`) : login, shell, routing avec garde de rôle, page comptes (admin) — 18/10
- [x] CLI `translate-factory web` (uvicorn ; assets `webui/dist` servis si présents) — 18/10
- [x] Tests : matrice de droits par endpoint, login/logout/révocation, CSRF (jeton absent/erroné/étranger refusé), audit_log — 18/10 (24 tests `tests/web/`)

### W2 — Pilotage du pipeline (pause / reprise / relance)

- [x] Couche `factory/orchestration/` : `JobManager` sur la table `jobs` — exécuteur local (pause coopérative entre unités via `checkpoint` branché sur `prepass.map`/`run_prepass`/`run_translation`) + pont Temporal injectable (signaux `pause`/`resume`/`stop` du BookWorkflow) — 18/10
- [x] Sémantique : pause sans couper une unité, reprise à l'unité suivante non finalisée (zéro doublon par clés d'idempotence), relance = nouvelle ligne `jobs` append-only, `recover()` marque les jobs orphelins (crash) en échec relançable — 18/10
- [x] **Arrêt dur (corrigé le 20/10)** : l'arrêt était coopératif (drapeau lu entre deux unités) — les requêtes LLM en vol continuaient et les unités suivantes (réparations) étaient encore lancées après l'arrêt. `JobManager.stop()` annule désormais la tâche d'exécution locale (`asyncio` → requêtes HTTP abandonnées, aucune nouvelle lancée) et, en mode durable, **annule le workflow** Temporal (les activités en cours et leurs requêtes LLM sont interrompues) ; le job finit en `canceled` (pas `failed`), la tentative interrompue est journalisée `llm_calls.status="canceled"` (invariant 9) et l'unité interrompue est reprise au rerun (idempotence). La pause reste coopérative (une unité n'est jamais coupée en plein milieu) — 20/10
- [x] **Reprise sans perte (vérifié le 20/10)** : un arrêt au milieu d'un run **ne perd pas le travail déjà fait** — mesuré sur le pipeline réel : les chapitres **finalisés** restent en base et sont **sautés** au relancement (zéro appel LLM), et les appels du chapitre interrompu déjà payés (analyse de scène, passe de traduction) sont **repris du cache idempotent** (frontières de commit de l'étape) : le relancement ne paie que ce qui a été interrompu. Test de non-régression : `tests/integration/test_translation_pipeline.py::test_stop_keeps_finalized_chapters_and_reuses_paid_calls`. Limite connue : la **finalisation** du chapitre interrompu (ses lignes `Translation` `accepted`/`flagged`) n'aboutit qu'au rerun — le texte existe entre-temps dans le cache des payloads, il n'est pas repayer — 20/10
- [x] **Retry avec temporisation (20/10)** : les retries de la passerelle étaient rejoués **à la milliseconde** — une panne transitoire du backend (502, changement de poids) épuisait le budget de tentatives en une seconde et le chapitre échouait alors que le backend était disponible deux secondes plus tard. Nouveau réglage `FACTORY_LLM_RETRY_BACKOFF` (défaut 2 s, double à chaque essai, annulable) : même esprit que le backoff d'activité Temporal (`RETRY_POLICY`), mais dans l'exécuteur local. Un chapitre dont le QA échoue définitivement n'est **jamais publié sans verdict** (invariant 5) ; les autres chapitres vont au bout et le job finit en `failed` — le relancement ne repaye pas les appels déjà réussis — 20/10
- [x] Endpoints `/api/works`, `/api/works/{id}`, jobs `POST .../jobs` + `pause|resume|stop|rerun`, SSE `/api/works/{id}/events` (bus d'événements avec rejeu d'historique) ; `cli.py` `prepass`/`translate` passés par les mêmes fonctions d'étape — 18/10
- [x] Migration `0009_jobs_result.py` (`jobs.result`, résumé d'étape — extension du modèle du plan §3) — 18/10
- [x] **La CLI crée ses jobs (21/10)** : `cli.py` `prepass`/`translate`/`bench` exécutaient l'étape **en direct** — aucun job n'était créé : le run était invisible dans la webui (ni progression, ni arrêt, ni relance) et échappait au verrou « étape déjà en cours », laissant un run CLI et un run webui écrire en parallèle sur la même œuvre. Les trois commandes passent désormais par `JobManager.start()` + `wait()` (contrat déjà prévu : la docstring de `wait()` nomme la CLI) avec `triggered_by=cli` ; `translate --temporal` passe par le pont du gestionnaire (`RealTemporalBridge`, `params.temporal`) au lieu de démarrer le workflow en direct. Conséquence documentée : `recover()` ne réclame **pas** les jobs exécutés par un autre processus (`CLI_TRIGGERED_BY`) — un job CLI en cours n'est pas marqué en échec au redémarrage de la webui (sinon : croix levée, double exécution) ; un job CLI mort reste visible et **arrêtable** depuis la webui (`/jobs/{id}/stop`, drapeau persisté pris en compte au prochain checkpoint). Ajout `BenchResult.from_dict()` (inverse d'`as_dict()`, pour le bilan persisté dans `jobs.result`) — 21/10 (`tests/orchestration/test_cli_jobs.py`, `test_manager.py::test_recover_does_not_reclaim_cli_jobs`)
- [x] Écrans : tableau de bord (œuvres, chapitres, bible, coût LLM, jobs actifs), fiche œuvre / timeline des étapes avec lancer/pause/reprise/arrêt/relance (avertissement des conséquences), historique de jobs, progression SSE en direct — 18/10
- [x] Tests : pause/reprise d'un pré-passe simulé sans perte ni doublon, arrêt + relance idempotente, crash recovery + `recover()`, machine à états (erreurs), signaux Temporal (pont factice), API jobs + droits (reader/éditeur), SSE — 18/10 (12 tests `tests/orchestration/`, `tests/web/test_pipeline_api.py`)
- [x] **Pipeline complet depuis la fiche œuvre (22/10)** : stage `pipeline` (`orchestration/stages.py`, ordre `PIPELINE_STAGES` = ingest → prepass → translate → audit → export) qui enchaîne les exécutables de production via le registre du gestionnaire — **arrêt automatique à la première erreur** (le message nomme l'étape fautive, les étapes suivantes ne démarrent pas), pause/reprise/arrêt coopératifs entre deux étapes et à l'intérieur de chacune ; **jamais de reprise à zéro** : une étape déjà faite et toujours valide est *sautée* (bilan `skipped`), seul ce qui reste s'exécute — `ingest` (destructrice : remplace l'IR) uniquement si l'œuvre n'a aucun chapitre, `prepass` si la bible est déjà gelée pour l'IR courante (manifeste `prepass-<œuvre>`, anti re-dérivation), `translate` s'il ne reste rien à traduire (même sélection que `run_translation` : une traduction finale n'est jamais refaite), `audit`/`export` si leurs entrées n'ont pas changé depuis leur dernière exécution réussie (empreinte append-only `_work_inputs_stamp` portée par `jobs.result`, options d'export incluses) ; `force` (relance) neutralise les sauts ; options **par étape** dans `params` (`{"translate": {"force": true}, "export": {...}}` — jamais de mélange de clés), refus **explicite** du mode durable (`translate.temporal`) dans un enchaînement local (lancer l'étape Traduction seule pour l'activer) ; verrou d'exécution pipeline ↔ étapes couvertes (pas de double exécution d'une étape sur la même œuvre) et garde-fou budget (`budgetstate.LLM_STAGES`) ; webui : ligne « Pipeline complet » en tête des étapes, bouton « Lancer tout le pipeline » avec dialogue de conséquences, progression par étape (`jobs.progress.phase`) — 22/10 (`tests/orchestration/test_pipeline_chain.py` : 10 scénarios, `tests/web/test_pipeline_api.py`)

### W3 — Éditeur de bible + assistant synonymes

- [x] Domaine `factory/bible/` : édition versionnée (`version = max+1`, `auteur="human"`, append-only), verrou optimiste (`expected_version` → 409), `invalidate_stale` branché, aperçu d'impact **sans écriture** (`impact_preview`), historique + diffs v_n→v_n+1 — 18/10
- [x] Endpoints : `GET /api/works/{id}/bible`, `GET .../entities/{eid}`, `PATCH .../entities/{eid}` (invalidation optionnelle), `POST .../impact`, `POST .../synonyms` — 18/10
- [x] Assistant synonymes : prompt `prompts/v3/synonyms.md` (la version active est v3, pas v2 comme écrit au plan), sortie structurée JSON, appel tracé via la passerelle (rôle `analyst`, jamais `translator`), cache par clé d'idempotence `(entity, version, prompt, hash du contexte)` — 18/10
- [x] Écrans : éditeur d'entités (filtre par type, fréquence, 1re apparition), formulaire de décision (forme cible, stratégie, justification, bornes, raison), aperçu d'impact, assistant synonymes (« Utiliser »), historique + diffs — 18/10
- [x] Tests : édition → nouvelle version `human` → marquage `stale`, jamais d'écrasement (append-only), verrou optimiste, aperçu sans écriture, synonymes stub (tracés `llm_calls` rôle `analyst`, cache), droits (reader/éditeur) — 18/10 (9 tests `tests/web/test_bible.py`)

### W4 — Relecture de traduction, audit, export

- [x] Relecture : vue bilingue source/cible par chapitre et par segment, résultats QA déterministes + verdict du juge (score, modèle), historique de tentatives — 18/10
- [x] Édition manuelle : `PATCH /api/segments/{id}` → nouvelle ligne `attempt = max + 1`, `model="human"`, `status="accepted"`, tentatives précédentes conservées (`superseded`, provenance intacte — invariant 9) ; marquage accepté/flaggué ; raison journalisée — 18/10
- [x] Re-traduction ciblée : `retranslate_segments` (`factory/translation/pipeline.py`) — mécanique de réparation ciblée (`repair_window`), nouvelles tentatives par segment ou par chapitre (`force=true`) ; sinon job `translate` avec `only_chapters` (seul le `stale` est retraité) — 18/10
- [x] Audit : `GET /api/works/{id}/audit` (signalements `arc_audit`), `POST .../invalidate` (marquage `stale` + compte de segments), saut vers l'éditeur de bible — 18/10
- [x] Export : `POST /api/works/{id}/export` (job idempotent), téléchargement `GET /api/artifacts/{id}` (identifiant encodé, confinement au dépôt d'artefacts — pas de lecture arbitraire), `GET /api/llm-calls` (coûts par rôle) — 18/10
- [x] Écrans : Relecture (édition, re-traduction, accepter/flaguer), Audit (signalements + invalidation + coûts LLM), Export (déclenchement + téléchargements) — 18/10
- [x] Tests : édition humaine = `attempt+1`, re-traduction ciblée segment/chapitre, audit + invalidation, export idempotent + téléchargement sûr, droits (reader/éditeur) — 18/10 (9 tests `tests/web/test_review.py`)

### W5 — Durcissement et documentation

- [x] Revue sécurité applicative : en-têtes (CSP, `nosniff`, `Referrer-Policy`, `X-Frame-Options`, `Permissions-Policy`), bornes de corps de requête (413 au-delà de 64 KiB, `content-length` requis), cookies `Secure`/TTL configurables (`web_cookie_secure`, `web_session_ttl_hours`), journal d'audit — 18/10
- [x] Seeds et migration de rôles : CLI `translate-factory web-user` (création/mise à jour de compte hors UI, révocation des sessions à toute réinitialisation de mot de passe) — 18/10
- [x] `AGENTS.md` (ligne UI du tableau de stack, documents), `architecture.md` (non-objectifs + conteneurs : la webui optionnelle ne change pas les invariants 1–9), `docker-compose.yml` (service `web`, stage `webui` dans le `Dockerfile`) — 18/10
- [x] `docs/deployment.md` : exemples reverse proxy Caddy + nginx (TLS, rate limiting, SSE sans buffering, `client_max_body_size`), répartition application/proxy — 18/10
- [x] Conf LLM : service litellm retiré du compose (aucun hébergement LLM — endpoint distant via .env + models.yaml) ; webui **Audit → Configuration LLM** : conf résolue (clé masquée) + test de chaque rôle par appel minimal tracé (GET /api/llm/config, POST /api/llm/test) — 18/10
- [x] Tests end-to-end légers : parcours login → pause → retouche bible (v2 `human` + invalidation) → reprise → job done, traçabilité complète vérifiée dans `audit_log` ; en-têtes de sécurité + borne de taille — 18/10 (`tests/web/test_e2e_flow.py`, `test_auth.py`)

> **Parité webui / actions** : inventaire des manques dans `docs/rapport-parite-webui.md` (import d'œuvre, bible éditable complète, bench, provenance, budget, archivage...) avec phasage W6.1–W6.5 — **exécuté, voir W6 ci-dessous**.

### W6 — Parité des actions (rapport : `docs/rapport-parite-webui.md`)

- [x] W6.1 Import d'œuvre : `POST /api/works/ingest` (multipart TXT/EPUB, 64 Mo, langue source/cible, `work_id` optionnel) via `ingestion.pipeline.ingest_file`, `GET /api/works/{id}/ingestion-report`, écran Import (rapport + fiche) — 18/10. **Asynchrone le 19/10** : le POST répond 202 avec un job `ingest` (orchestration D-W3, fiche œuvre créée à la réception), progression diffusée (`jobs.progress` : `parsing` → `building` par chapitre → `saving` → `done`, décodage/parse en thread pour garder l'API réactive) et affichée par l'écran Import (barre de progression + phase) ; rapport complet (provenance incluse) porté par `jobs.result`, erreurs d'ingestion (trous/doublons/encodage) en `failed` ; `chapter_regex` validée à la réception ; le stage `ingest` honore `chapter_regex` — 19/10
- [x] W6.2 Bible complète : migration `0010_bible_families.py` ; `factory/bible/edit.py` étendu aux familles alias / faits (supersede) / matrice d'appel / relations / guide de style (append-only `human`, verrou optimiste sur la dernière version de la lignée, `invalidate_stale`) ; endpoints `POST/PATCH .../bible/{famille}` ; alias `human` préservés à la re-dérivation ; vue courante dédupliquée (`load_bible`) ; éditeur en onglets (entités, matrice, relations, style) + alias/faits par entité — 18/10
- [x] W6.3 Évaluation : stage `bench` (params `sample_size`/`is_witness`/`probe_size`) + `POST/GET /api/works/{id}/bench` (`BenchResult` + `ContaminationReport` persistés) ; `POST /api/calibrate` (jeu annoté JSONL → accord + seuil suggéré) ; écran Évaluation — 18/10
- [x] W6.3 Provenance : `GET /api/llm-calls/detail` (paginé, filtres rôle/run/statut), `GET /api/llm-calls/{id}/payload` (brouillon décodé), `GET /api/works/{id}/runs` (manifestes) ; écran Provenance — 18/10
- [x] W6.4 Budget : `GET /api/budget` (plafond, consommé, statut auto 90 %/100 % + état opérateur dérivé de `audit_log`), `POST /api/budget/{pause,resume,stop}` [éditeur], refus des étapes LLM hors état `running`, badges UI — 18/10
- [x] W6.4 Options de stages : `concurrency`/`chapters` (pré-passe), `force`/`only_chapters` (traduction), `glossary`/`output_dir` (export, confiné au dépôt d'artefacts) exposées dans l'UI — 18/10
- [x] W6.4 Archivage d'œuvre : `DELETE /api/works/{id}` (marquage `archived_at` + copie de la source dans `archive_dir`, refus si job actif, conséquences affichées) — 18/10. Suppression définitive d'une œuvre **archivée** : `DELETE /api/works/{id}/purge` (refus 409 hors archivage, confirmation UI) — purge complète en base (`persist.purge_work`, FK enfants d'abord : IR, traductions/QA/risques/termes, bible, résumés, style, jobs) ; conservés `audit_log` (append-only, purge tracée avec ses volumes) et `llm_calls`/`runs` (journal de coût — `budgetstate` somme `llm_calls.cost_usd`) ; fichiers non touchés — 19/10
- [x] W6.5 Système : `GET /api/system/health` (DB, Temporal, endpoint LLM), `GET/DELETE /api/auth/sessions` (ses propres sessions) ; écran Système — 18/10
- [x] Thème clair/sombre persistant : migration `0012_user_theme.py` (`users.theme`), `PUT /api/auth/theme` [CSRF, audité] + `theme` dans `UserOut` ; préférence par **compte** (survit déconnexion/navigateurs), miroirée dans `localStorage`, `theme=null` = suivi navigateur (`prefers-color-scheme`) ; `webui/src/theme.ts` + bascule synchrone sans re-rendu — 20/10. **Bug F5 corrigé** : la restauration du thème était un `<script>` **en ligne** de `index.html`, refusé par la CSP (`script-src 'self'`, pas de `'unsafe-inline'`) — la bascule sombre était perdue à chaque rechargement malgré la sauvegarde `localStorage` ; le boot du thème est désormais l'asset externe `public/theme-boot.js` (anti-flash conservé, CSP inchangée), contrat testé par `test_static.py::test_theme_boot_is_csp_compliant` — 20/10
- [x] Progression des jobs : colonne `jobs.progress` (migration `0011`) + hooks `progress` (`{phase, current, total, message}`) dans le map, la pré-passe (7 phases, échelle unique monotone), la traduction et la re-traduction (par chapitre), phases grossières pour ingest/audit/export/bench ; persistance + événements SSE `job.progress` ; barre de progression dans la timeline et l'historique des jobs — 18/10
- [x] Progression **fine pour toutes les étapes** : sous-étapes intra-chapitre de la traduction (phases `traduction` : analyse de scène, passe, finalisation ; `qa` : juge, rondes de réparation, verdict) ; paliers **par chapitre** pour l'audit (`variantes terminologiques`, `entités sans décision`, phase simple `tu/vous`) et l'export (`chapitres`, `glossaire`, `écriture`) ; phases du banc (`échantillon` → traduction de l'échantillon → `sondes de contamination` → `extrapolation`) ; progression du mode durable Temporal (relecture DB, message `via Temporal`, `manager._watch_temporal_progress`) ; `chapters.status` tenu à jour par le pipeline (`translated`/`flagged`/`stale`, plus monostate `ingested`) avec libellés dashboard — 20/10
- [x] Regroupement des appels LLM par modèle (rapport `docs/rapport-regroupement-modeles.md`) : `models.yaml` réécrit autour d'un **écrivain** unique (`NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL` : scène + traduction + réparation) et d'un **juge** petit dédié (`translategemma-4b-it.Q4_K_M`, famille distincte — invariant 5, **sans raisonnement** : `thinking: false`) ; nouveau rôle `reviewer` pour la relecture de nomenclature de la pré-passe (le `judge` 4B ne la fait plus) ; **règle de famille générale** (la famille de base apparaît dans le nom dérivé : `translategemma` ⊃ `gemma`) — le garde-fou `family_conflicts` devient effectif sans table de dérivés à maintenir, et couvre désormais aussi l'auto-relecture `reviewer`/`analyst` ; sondes de contamination en **deux vagues** (traductions, puis jugements) ; **porte d'affinité modèle** (`llm/affinity.py`) remplaçant le sémaphore FIFO du plafond LLM, **bornée en équité** (`batch` requêtes consécutives max : l'autre modèle n'attend jamais plus de `batch` requêtes — pas de blocage en tête de file) ; `models.yaml` en `version: 4` — 20/10
- [!] **Invalidation à anticiper** : le changement de modèle de l'écrivain change le `spec` du rôle, donc la clé d'idempotence de la traduction → **tout le corpus déjà traduit est invalidé et re-traduit** (invariant 6), verdicts de QA compris. Comportement attendu d'un build, mais le pilote 100 chapitres repart de zéro sur le corpus intégral — à annoncer avant de lancer le pilote
- [x] Progression affinée de la pré-passe : échelle **par phase** (`current`/`total` remis à zéro à chaque type de requête, plus de barre globale monotone qui collait à ~94 % pendant les résumés) et palier par appel de pliage sur les résumés (`summaries.fold_call_count` + `summary_fold_plan` : le plan annoncé = les paliers émis), palier par appel de validation sur la réduction (`reduce.resolve_entities` : segments « validation des variantes » / « validation des types » remis à zéro par type de requête, puis « persistance ») — 19/10 (`prepass/pipeline.py`, `prepass/summaries.py`, `prepass/reduce.py`, contrat testé dans `test_prepass_pipeline.py::test_prepass_progress_per_phase`)
- [x] Reprise réellement incrémentale de la pré-passe : persistance **au fil de l'eau** de chaque unité (appels de pliage des résumés, validations de la réduction : `session.commit()` après chaque appel, puis à chaque frontière de phase) — auparavant tout le hors-map vivait dans la transaction de fin d'étape, et un arrêt pendant/après les résumés roll backait leurs `llm_calls` : la reprise re-générait les résumés (invariant 6 enfreint) — 19/10 (`prepass/summaries.py`, `prepass/reduce.py`, `prepass/pipeline.py`, régressions `test_prepass_resume_after_mid_fold_failure_reuses_done_folds` et `test_prepass_stop_after_summaries_keeps_them_on_restart`)
- [x] Relecture du juge découpée en lots bornés (`review.JUDGE_CHUNK = 40`) : un seul lot de `TOP_N` (200) décisions faisait déborder la génération du juge (verdicts + raisonnement `mid`), les deux tentatives tombaient en timeout 1200 s et l'échec final était illisible (« tous les modèles ont échoué () ») — 20/10 (`prepass/review.py` : lots avec clé d'idempotence et commit par unité, paliers « relecture/arbitrage/persistance » ; `llm/gateway.py` : le message d'échec nomme le type de l'exception et les lignes `error` sont commitées (invariant 9) ; validé live : lot de 40 décisions = 80 s, 3510 tokens, sortie conforme)
- [x] Migrations : commande `translate-factory migrate` (Alembic programmatique, URL `FACTORY_DB_URL`, verrou advisory PostgreSQL) + application automatique au démarrage de `web`/`worker` (`db/migrate.py`) — une base PostgreSQL en retard est mise à niveau au lieu de faire 500 (cas `works.archived_at` après 0010) ; `env.py` : SelectorEventLoop sous Windows (exigence psycopg) ; chaîne 0001→0010 vérifiée sur PostgreSQL 16 (test intégration conditionné `FACTORY_TEST_PG_URL`) — 18/10
- [x] Page d'erreur 404 de la SPA = `index.html` : toute URL GET/HEAD inconnue hors `/api/` rend le shell de l'app (statut 404 conservé) — deep links, refresh et liens périmés tombent sur le routeur client ; les 404 de l'API restent JSON — 19/10 (`factory/web/app.py` `SpaStaticFiles`, `tests/web/test_static.py`)
- [ ] W6.5 (P3 volontaire) Édition de la conf depuis l'UI (budget, concurrence, batch, `models.yaml`) — hors périmètre retenu : `.env`/`models.yaml` restent la source de vérité

### W7 — Ergonomie et aide contextuelle (utilisateur non technique)

- [x] Socle d'aide front (`webui/src/help/`) : `content.ts` (≈ 90 sujets : langage courant + complément technique + étapes + avertissement + sujets liés ; ≈ 60 libellés d'interface), `index.tsx` (`HelpTip`, `HelpField`, `HelpNote`, `Term`, `ErrorNote`, `useConfirm`/`usePrompt`) — 21/10
- [x] Bascule **« Mots simples »** (`SimpleModeProvider` + `useT()`) : reformulation des libellés (étapes, états, rôles, colonnes, boutons) et explication de ligne par étape — **aucune fonction retirée**, options avancées et données brutes toujours accessibles ; préférence en `localStorage`, aucun effet serveur — 21/10
- [x] Écran **« Guide & aide »** (`/guide`) : démarrage rapide (six étapes), explication longue par écran, glossaire, questions fréquentes, recherche plein texte, lien profond `#topic-<id>` depuis chaque infobulle — 21/10
- [x] Amorçage : carte « Bienvenue » dismissible sur le tableau de bord + colonne « Suite » (ce qu'il reste à faire, et pourquoi) par œuvre (`webui/src/pages/nextStep.ts`) — 21/10
- [x] Annotation de **tous les écrans** (import, fiche œuvre, bible, relecture, audit, évaluation, export, provenance, système, comptes) : infobulle « ? » sur chaque champ/option/bouton/colonne, phrase d'explication sous chaque champ, ton guidé — 21/10
- [x] Actions risquées : `window.confirm` / `window.prompt` remplacés par des dialogues qui listent les conséquences (archivage, purge, invalidation, relance d'étape, suppression de compte, réinitialisation de mot de passe, fermeture de session) — 21/10
- [x] Build front vert (`tsc --noEmit` + `vite build`) ; aucune modification du contrat API ni du backend — 21/10

> **Note** : l'aide est *additive* — aucune fonctionnalité n'est retirée ni masquée, y compris en mode guidé. Le contenu d'aide est une constante de compilation du front (invariant 1 : aucune clé de cache ou de routage calculée sur du texte libre côté serveur).

### W8 — Interface multilingue (langue par défaut : l'anglais)

- [x] Format du bundle (`webui/src/i18n/types.ts` + `factory/locales/bundle.py`) : `strings` / `labels` / `help`, chaque chaîne portant son `context` d'usage et le lien vers son aide contextuelle (`help`) — 511 chaînes sur 599 liées à un sujet d'aide — 21/10
- [x] Sources par parties (`locales/parts/<partie>.<langue>.json`, ~750 clés EN/FR : 599 chaînes, 56 libellés, 110 sujets d'aide) + fusion contrôlée (`npm run i18n:bundle` / `i18n:check`) → `locales/en.json` (source) et `locales/fr.json` — parité des clés, liens d'aide et doublons vérifiés à la fusion — 21/10
- [x] Runtime front (`webui/src/i18n/`) : `useI18n()` (`t(key, params?)`, `label(key)`, `help(topic)`), sélecteur de langue dans l'en-tête et sur l'écran Système, préférence mémorisée (`localStorage`), bundles `en`/`fr` importés à la compilation — **langue par défaut : l'anglais** — 21/10
- [x] Tous les écrans migrés vers `t()`/`label()`/`help()` (app shell, connexion, guide, système, tableau de bord, fiche œuvre, import, bible, relecture, audit, évaluation, export, provenance, comptes) — aucune chaîne visible codée en dur ne reste — 21/10
- [x] Ajout d'une langue par le modèle configuré (rôle `translator`, prompt `prompts/v3/ui_locales.md`) : `POST /api/locales` traduit le bundle source **par lots**, écrit `locales/<code>.json`, journalise chaque appel (`llm_calls`) ; progression suivie (`GET /api/locales/{code}/progress`) ; suppression réservée à l'administrateur, langue source protégée — 21/10
- [x] Contrats API : liste/lecture des bundles **publiques** (l'écran de connexion choisit sa langue), écriture réservée aux éditeurs+, code de langue validé (pas de traversée de chemin) — 21/10
- [x] Déploiement : `COPY locales` dans les deux étages du Dockerfile, `FACTORY_LOCALES_DIR` documenté dans `.env.example` — 21/10
- [x] Tests : `tests/web/test_locales.py` (9 scénarios : liste publique, bundle public, droits, traduction + tracé `llm_calls`/audit, codes normalisés, suppression) — 123 tests `tests/web` verts — 21/10

> **Validation (18/10)** : 628 tests verts (34 tests ajoutés : ingest, familles de bible, évaluation, provenance, budget/système/sessions/archivage), mypy strict et ruff clean, build front vert.

> **Validation (18/10)** : 588 tests verts (W1–W5 : 55 tests web + 7 orchestration + 526 M0–M6), mypy strict et ruff clean, build front vert, migrations 0001→0009 vérifiées sur PostgreSQL 16. Webui complète : authentification/rôles, pilotage du pipeline (pause/reprise/relance + SSE), éditeur de bible versionné avec assistant synonymes tracé, relecture bilingue (édition humaine, re-traduction ciblée), audit/invalidation, export avec téléchargements confinés.

## Série littéraire — suites et œuvres du même univers

Plan : `docs/` (rapport d'analyse « Support natif des suites »). Objectif : traduire une série livre par livre en garantissant la continuité du lexique, en héritant du résumé de l'œuvre précédente — CLI + webui.

- [x] **P0 — Socle données** (migration `0013_work_relations`) : table `work_relations` (`sequel` | `same_universe` | `prequel`, unicité `(work_id, related_work_id, kind)`, index) + colonnes de provenance `origin_work_id`/`origin_ref_id` sur les 7 familles de bible (entities, aliases, term_decisions, character_facts, entity_relations, address_matrix, style_guide — pas de FK, la provenance survit à la purge, comme `supersedes_id`). Modèles `factory.models.relations` (`RelationKind`, `WorkRelation`), ORM, `Bible.prior_summary`/`prior_kind`. `purge_work` supprime les relations (les deux sens) ; `work_dependents` expose les œuvres filles — 21/10
- [x] **P1 — Déclaration** : `ingest --relation {sequel,same_universe,prequel} --of <work_id>` (CLI), `POST /api/works/ingest` (forms `relation`/`related_work_id`), params de job jusqu'à `run_ingest_stage` ; validation D7 dans `factory.bible.inherit` (pas d'auto-lien, parent existant et non archivé, **langue cible identique**, acyclicité de la chaîne de lecture, un seul prédécesseur `sequel`, avertissement si langue source différente) ; endpoints `GET/POST /api/works/{id}/relations`, `DELETE …/relations/{kind}/{related}`, `POST …/inheritance/refresh` (CSRF, rôles) ; `WorkOut.relations` ; purge refusée (409) si des œuvres filles héritent ; CLI `series` + `inherit refresh`, `status` affiche les relations — 21/10
- [x] **P2 — Héritage du lexique** (`factory.bible/inherit.py`) : **copie matérielle** parent → enfant (`auteur="inherited"`, `origin_work_id`/`origin_ref_id`), IDs d'entité re-mintés par `prepass.reduce.entity_id` (déterministes) ; profils D3 — `sequel` hérite faits/relations/matrice/style ; `same_universe` filtre le lexique aux entités réellement présentes dans le texte de l'enfant (Aho-Corasick) et n'hérite ni faits ni relations par défaut (anti-spoiler) ; `prequel` : terminologie seule (ni faits ni résumé) ; idempotent (une ligne déjà copiée est sautée) et **divergence locale respectée** (jamais d'écrasement d'une ligne `human`). Intégration pré-passe : `run_prepass` hérite avant extraction (`--no-inherit`), `reduce` préserve les entités héritées de l'élagage et ne duplique pas leurs formes d'alias, la nomenclature ne re-tranche pas une décision héritée et la relecture (review → council) ne porte que sur le local, guide de style seedé puis enrichi (`STYLE_INPUT_VERSION = 3`) — 21/10
- [x] **P3 — Contexte et invalidation** : résumé de l'œuvre de référence **lu à travers** par `load_bible` (jamais copié, `Bible.prior_summary`/`prior_kind`) → bloc « RÉSUMÉ DE L'ŒUVRE PRÉCÉDENTE » (ou « CONTEXTE DU MÊME UNIVERS ») dans le préfixe stable **et** le préfixe-scène (budget `WORK_SUMMARY_CHARS`), continuité du chapitre 1 (le début n'est jamais nu), transmis au **juge** ; `(ref, version, kind)` dans les refs du `context_hash` **et** du `scene_hash` (parité structurelle avec `invalidation._recompute_hash`, testée) ; `inherit refresh` (CLI + API) rejoue la copie puis `invalidate_stale` (invariant 6) — 21/10
- [x] **P4 — Webui + i18n** : `ImportPage` (sélecteur de relation + choix de l'œuvre de référence + avertissement langue cible), `DashboardPage` (badge « Suite de / Même univers que / Préquelle de »), `WorkPage` (encart Série littéraire + bouton « Actualiser l'héritage »), badges « hérité » sur les lignes de bible (`BibleFamilies`/`BiblePage`) ; 22 chaînes + sujet d'aide `import.series` en EN/FR (`locales/parts`), bundles re-générés, build front vert — 21/10
- [x] **P5 — Tests** : `tests/unit/test_series_inheritance.py` (24 scénarios : validation des relations et cycles, copie + provenance + idempotence + divergence `human`, profils D3, résumé lu à travers, blocs/empreintes/juge, parité `_recompute_hash`, gardes purge, survie du lexique hérité à la re-dérivation du pré-passe) — 21/10
- [ ] Points restants (hors MVP) : « contexte série » dans les prompts d'extraction (serait livré en `prompts/v5` avec bump de version) ; audit de **dérive inter-ouvrages** (comparaison `target_form` local vs `origin_ref_id`) dans `audit` ; vue « série » groupée dans le tableau de bord ; table `universes` + ordre manuel si la webui réclame un tri propre ; export glossaire marquant les termes hérités

## Risques à surveiller (à cocher à chaque jalon)

- [ ] Coût du pilote dans les prévisions (sinon : Batch, caching, repli)
- [ ] Dérive stylistique mesurée sur échantillons à intervalles réguliers
- [ ] Qualité de la pré-passe (collisions résiduelles = 0)
- [ ] Biais du juge calibré sur le jeu annoté (200 segments)
- [ ] Limites de débit fournisseur (jetons RPM/TPM, backoff, fallback)
- [ ] Modèle épinglé dans le manifeste, alerte sur changement en cours de run
- [ ] Pilote ja→fr sur une œuvre peu diffusée (piège de contamination) : calibration de `RATIO_BOUNDS` et re-pilote d'extrapolation de coût (R8) — avant toute mise à l'échelle de la paire (plan §6.7)
