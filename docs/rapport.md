# Rapport consolidé — état technique, décisions et points ouverts

> **Mise à jour 27/10/2026** — le travail restant (qualité du pipeline, nommage, validation,
> évaluation, SOTA avancé C3) est porté par le **plan unique `docs/plan.md`** et la checklist
> `docs/CHECKLIST.md`. Les tableaux de ce rapport (§1, §3.4, §10) sont des instantanés du
> 22/10 : en cas d'écart, `docs/plan.md` et `docs/CHECKLIST.md` font foi. Le compteur de
> non-regression courant est celui de la CHECKLIST.

**translation-factory** · état au **22/10/2026** · fusion de six rapports d'analyse et de
trois checklists (voir §11 Sources). Ce document est **le** rapport du projet :
il remplace les rapports `rapport-audit-sota`, `rapport-multilingue`,
`rapport-parallelisation-llm`, `rapport-parite-webui`, `rapport-regroupement-modeles`,
`rapport-schemas-et-contexte-llm` et les checklists `CHECKLIST-sota`,
`CHECKLIST-multilingue` (absorbés puis supprimés). L'état d'avancement case par case
est porté par `docs/CHECKLIST.md` (checklist unique).

**Note de méthode** : chaque affirmation des rapports sources a été revérifiée contre
le code et les tests le 22/10/2026. Un statut « fait » signifie code **et** test
présents ; un statut « mesuré » exige une exécution que la consolidation n'a pas
rejouée (marquée « mesure non rejouée »). Compteur a la date du 22/10 :
**964 tests verts** (1 skip), `mypy --strict` et `ruff` propres, build webui
(`tsc` + `vite`) et `i18n:check` verts — 22/10.

---

## 1. Synthèse par domaine

| Domaine | État | Ce qui reste |
|---|---|---|
| Ingestion TXT/EPUB multilingue | **Fait** (encodage déterministe, replis « jamais 0 chapitre », codes de langue locaux, volumes, assistant LLM de règle `chapter_regex`) | — |
| Pré-passe / bible | **Fait** (map-reduce, réduction + validations LLM, nomenclature, guide de style, résumés arc/œuvre, relecture `reviewer` + conseil loté, gel versionné) | résolution (et non seul signalement) des collisions résiduelles |
| Traduction / QA | **Fait** (analyse de scène, traduction segmentée, juge MQM multi-passes, réparation ciblée bornée, routage accepted/flagged) | refine source-ancré (C3.1) |
| Orchestration / reprise | **Fait** (Temporal + `JobManager`, pause/reprise, **arrêt dur**, retry avec backoff, crash recovery, pipeline complet incrémental) | aucun (reprise harmonisee le 02/12, §4) |
| Parallélisme LLM | **Fait** (`fan_out` partout, `FACTORY_LLM_PHASE_CONCURRENCY`, stabilisation M4) | mesures d'impact (§4) |
| Export / typographie | **Fait** (EPUB reconstruit, JSONL bilingue, glossaire, typographie par profil de langue) | — |
| Webui (W1–W8) | **Fait** (auth, pilotage, bible éditable, relecture, audit, export, évaluation, provenance, budget, système, aide, i18n anglais ; autres langues générées à la demande) | édition de conf : hors UI **assumé** |
| Séries littéraires | **MVP fait** (P0–P5 : relations, héritage de lexique, résumé lu à travers, webui) | hors MVP : audit de dérive inter-ouvrages, contexte série dans les prompts (`v5`) |
| Modèles LLM / coûts | **Fait** (regroupement O1–O8, porte d'affinité, prix réels, budget, remise batch) | gates hardware et calibration (§6) |
| Schémas de sortie / contexte | **Fait** (F1-F15 traités ou assumés, prompts `v5`, `output_mode`) | mesures de validation chiffrées (§7) |
| SOTA avancé | **À faire** (C3.1–C3.4, QE de triage) | voir §3 |
| Protocole humain (M6) | **Outillage prêt** (bench stratifié, sondes, calibration κ, manifestes, brouillons) | exécution opérateur (§10) |

### 1.1 Lots fusionnes a `537771a` (02/12/2026)

Cinq lots fusionnes, verifies contre le code ; la verification PostgreSQL (suite PG 1815/0,
migrations 0001->0029, restauration) reste celle du lot docs precedent, non dupliquee ici.

- **V-9 (instrument)** : sonde `judge_length_bias` et sous-commande `probe judge-length-bias`
  (`--stub` biaise/neutre, `--threshold`, `--max-items`) ; **mesure LLM reelle (02/12,
  n = 60 paires)** : sonde `alert` (p = 0,0048, plus long note plus bas), test apparie signe
  p = 0,132 (t exact p = 0,052, permutation p = 0,052) -> biais non confirme, reste ouvert ;
  juge substitue `deepseek/deepseek-v4.1-flash-1017` (`thinking:off`), `qwen/qwen3.8-flash`
  inutilisable (600-850 s/appel, erreurs repetees) ; 1 passe (production : 3), echantillon
  effectif 39 wpilot / 21 wwitness (au lieu de 30/30), p de la sonde anti-conservateur en
  conception appariee (120 items issus de 60 paires).
- **V-13 (corpus latin)** : fixture `v13-latin-copy-corpus.jsonl` (copie 0/25/50/100 %), test
  detection 100 % / 0 %, correctif `target_script` et detail additif `copy_similarity` ;
  decision de promotion en attente de mesure.
- **Garde budget** : `budget_token_cap` opt-in (`int | null`, desactive par defaut, ordre 11),
  `BudgetExceeded` non retryable nommant le plafond, avertissement unique par run sur les
  modeles sans cout catalogue quand `budget_usd` est arme.
- **Voisinage de reparation** : les cles de tentative repair / seconde chance / `scene_risk`
  incluent une empreinte stable des traductions voisines rendues (hashes seulement, jamais le
  texte brut) ; `scene_risk` utilise un instantane avant mutation. Re-key assume.
- **Sauvegarde systemd** (fusion `16f5b11`) : `deploy/factory-backup.service` +
  `deploy/factory-backup.timer` (quotidien 03:17 UTC, `EnvironmentFile`
  `/etc/factory/backup.env`, `User=factory`, destination `0700`, installation documentee) ;
  non installees sur un hote.
- **Garde budget bornee** : l'avertissement unique par run pour les modeles sans cout catalogue
  reste dedoublonne sur 1024 runs recents (FIFO), comportement inchange.

---

## 2. Acquis — ce qui ne doit pas être remis en cause

1. **IDs stables, jamais de texte brut** : toute clé de cache / d'idempotence est calculée
   sur IDs + versions (`translation_key`, `repair_key`, `judge_key`, `scene_key`,
   `_map_key`, `_inputs_digest`, `_context_hashes`). Exception assumée : `reduce-alias` /
   `reduce-type` sur formes compactes (sémantique du document d'origine).
2. **La bible décide avant la traduction** (pré-passe corpus, ordre de fréquence), régime
   **append-only** versionné (`auteur`, `supersedes_id`), décisions héritées jamais
   re-tranchées.
3. **Contexte déterministe** : matching exact Aho-Corasick (`AliasIndex`), fiches à date,
   résumés hiérarchiques, préfixe stable (prompt caching).
4. **Traduction directe source→cible**, sans pivot ; analyse de scène amont, sortie
   structurée JSON stricte (deux transports équivalents, §7).
5. **Juge d'une autre famille de modèles que le traducteur** (biais
   d'auto-préférence) ; jamais de jugement ni de réparation par le traducteur.
   Depuis la migration LiteLLM (D-M9), la règle de famille n'est plus détectée ni
   bloquée par le code : elle est portée par l'admin et rappelée par la carte-guide
   du rôle `judge` — responsabilité assumée et tracée.
6. **Invalidation comme dans un build** : `context_hash` sur IDs/versions ; un changement
   de bible, de modèle ou de contexte marque `stale` (la re-traduction est une décision
   d'opérateur avec `impact_preview`). Un changement de **prompt** (nom de version **ou**
   empreinte de contenu de `prompts/v5/`) change les clés d'appel et de ligne : une relance
   re-joue exactement l'étape concernée, sans marquer `stale` les traductions déjà publiées
   (`docs/plan.md` §2.3). Depuis le 02/12, les traductions voisines rendues dans le message de
   reparation entrent aussi dans la cle de tentative (empreinte stable des IDs et hashes,
   jamais le texte brut) ; re-key assume des tentatives existantes.
7. **Export typographique déterministe** par profil de langue ; reconstruction EPUB
   depuis l'IR.
8. **Parallélisme hybride** : bible gelée → arcs en parallèle → audit → re-traduction ciblée.
9. **Provenance complète** : `llm_calls` (erreurs, annulations, troncatures incluses),
   manifestes `runs`, payloads content-addressés consultables (webui Provenance).
10. **Nommage des entités — une décision n'existe que si elle a été tranchée**
    (D-N1…D-N11, `docs/plan.md` §4.2, livré 27/10, D-N11 le 05/12) :
    - **D-N1** : le repli « identité » n'est jamais persisté comme décision ; sans
      règle déterministe, l'entité reste **non décidée** (`(non décidé)` — déjà
      toléré en aval par l'assembleur et `check_names`).
    - **D-N2** : trois niveaux séparés — *mécanique* (translittération par profil
      source, forme indicative), *éditorial* (rôle `namer`, par lots, contextuel),
      *contrôle* (relecture croisée + conseil, routage par risque).
    - **D-N3** : le `namer` propose et justifie ; il ne détecte jamais les entités
      au runtime (Aho-Corasick, invariant 3) et ne voit que des IDs stables et des
      extraits référencés par ID de segment (invariant 1).
    - **D-N4** : aucune table ni règle par paire de langues dans le code — les
      principes de nommage vivent dans le prompt versionné `prompts/v5/namer.md`,
      paramétré par les langues source et cible ; les profils de langue ne portent
      que la translittération mécanique.
    - **D-N5** : la conservation (`keep`) est un **choix tracé** (stratégie,
      justification, confiance, auteur), jamais un défaut silencieux.
    - **D-N6** : revue à couverture complète et routage par risque : `keep` non
      confirmé sur un type commun, confiance basse ou collision vont au conseil
      même si le relecteur est d'accord.
    - **D-N7** : cohérence des entités composées vérifiée mécaniquement (alias
      inclus par sous-chaîne, table d'alias), signalée au relecteur ; jamais de
      réécriture automatique.
    - **D-N8** : provenance complète — `namer` dans `llm_calls`, clés d'idempotence
      sur IDs + versions ; les lignes `human` et `inherited` ne sont jamais
      re-tranchées.
    - **D-N9** : le rôle `namer` est **optionnel** avec repli `analyst` : aucune
      configuration existante n'est cassée.
    - **D-N10** : la politique de noms par œuvre (`characters`/`organizations`/
      `places`, `auto`/`translate`/`keep`/`meaningful`) entre dans le contexte et
      la clé du `namer` ; en série, copie depuis le parent si l'enfant est
      `NULL`/`auto`, choix local jamais écrasé.
    - **D-N11 (05/12/2026)** : la translittération mécanique est un **candidat**
      borné, jamais une décision en pré-passe normale ; le `namer` tranche toutes
      les entités non décidées, `transliterate` réutilise un candidat et la
      politique de noms est contraignante (`keep` forcé, `translate` routé au
      conseil). Seul le repli dégradé (prompt `namer.md` absent) persiste encore
      une décision mécanique, visiblement. Les décisions persistées ne sont jamais
      re-tranchées ; `confidence` est renseignée pour zh/ja après pré-passe
      fraîche, avec une sémantique inchangée (déclarée, non calibrée). Le caveat
      J1 « périmètre namer vide » est fermé (ablation 17,3 % vs 97,1 %).

Bancs et outils de mesure versionnés : `scripts/bench_llm_schema.py`,
`scripts/bench_judge_output.py`, `evaluation/bench.py`, `evaluation/calibration.py`,
`evaluation/contamination.py`.

---

## 3. Audit SOTA — écarts, corrections faites, reste

### 3.1 Écarts initiaux (18/10) — état

| Écart | Objet | État |
|---|---|---|
| A1 | audit déterministe sans QA, pas de juge MQM | **Acquis** depuis M2 |
| A2 | aucune métrique littéraire | **Reste** (C3.3) |
| A3 | réparation aspecifiée | **Acquis** (`repair_window`, 2 tentatives max) |
| A4 | pas de calibration du juge | **Acquis** (outillage) — mesure opérateur ouverte |
| A5 | QE (quota quality/effort) absent | **Reste** (P2 différé) |
| B5 | bench 20 segments, revue pré-passe TOP_N=200 non revue | **Résiduel** : bench stratifié + contamination acquis ; revue au-delà de 200 et **résolution** des collisions résiduelles restent à traiter |
| C1 | style-langue visible par traducteur | **Acquis** (contexte assemblé en amont) |
| C2 | pas de refine source-ancré | **Reste** (C3.1) |
| C3 | glossaire non diffusé dans la traduction | **Acquis** (noyau de bible top-50, §7 F5) |
| C4 | pas d'exemplaires de style dans le prompt | **Reste** (C3.2) |
| D1 | QA réactif, pas de dérive de style | **Acquis** pour la dérive de termes (`check_term_variants`) — mesure de dérive stylistique = suivi continu |
| D2 | pas d'audit par arc | **Acquis** (`audit/arc_audit.py`) |
| D3 | pas d'enrichissement fin d'arc des fiches | **Reste** (C3.4) |
| E | erreurs LLM opaques | **Acquis** (journal détaillé + erreurs commitées) |
| F | coût non sorti du budget | **Acquis** (prix `models.yaml`, `estimate_cost`, CLI `cost`) |

### 3.2 Corrections C1 (P0) — **faites** (18/10)

C1.1 résolution d'alias/fusion d'entités (variants + validation LLM bornée, plafond 100) ·
C1.2 résumés d'arc/œuvre (map-reduce plié, borné, réparé) · C1.3 coûts réels + budget
(prix par modèle, paliers 90 %/100 %) · C1.4 journalisation des échecs LLM ·
C1.5 contrôle mécanique des termes flexionné (frontières de mot, CJK par classes,
`preferred` repli) · C1.6 matrice d'appel automatique (formes d'appel extraites —
champ `address_forms` dans `prompts/v3|v4/extract.json` **et non v2**, erreur de
référence du rapport source corrigée ici).

### 3.3 Corrections C2 (P1) — **faites** (18/10), mesures ouvertes

C2.1 juge MQM multi-passes (majorité/médiane, mode renforcé) + outil de calibration
(`factory calibrate`, `POST /api/calibrate`, κ de Cohen, seuil suggéré) — **la mesure
d'accord reste à produire** (§10) ; C2.2 routage adaptatif (escalade d'effort sur
fenêtres à enjeu, réparation pilotée par signalement, matrice d'appel) ; C2.3 détection
d'omission (médiane de fenêtre, par profil source) ; C2.4 bench stratifié (`STRATA`,
quotas) + **piège de contamination** (pseudonymes, masque de nom, témoin marqué).

### 3.4 SOTA avancé C3 (P2) — **à faire**

- **C3.1 Refine source-ancré** : passe de « polish » contrôlé par extrait source
  (`translation/refine.py`), réservée aux fenêtres à enjeu, sortie structurée versionnée.
- **C3.2 Exemplaires de style** : 2–4 paires source→cible en démonstration (bloc 4bis),
  choisies par similarité de registre, **absentes du `context_hash`** (pas d'invalidation).
- **C3.3 Métriques littéraires** : littéralité/diversité (façon FastKASSIM), métrique
  QA-based (façon TREQA, corrélation à mesurer vs humain), protocole BWS/ESA pour les
  préférences humaines, seuil de péremption « dérive stylistique ».
- **C3.4 Enrichissement fin d'arc des fiches** : activité légère de mise à jour des
  `character_facts` (`revealed_at_chapter`) en fin d'arc, append-only + `invalidate_stale`.
- **QE de triage** (cascade quality/effort) : différé, en amont de C3.1.

---

## 4. Parallélisme des appels LLM — fait, mesures ouvertes

**Constat d'origine** (20/10) : `FACTORY_LLM_MAX_CONCURRENCY` ne fait que **plafonner**
les requêtes en vol ; les boucles séquentielles ne le saturaient jamais. D'où la
distinction désormais en place : `FACTORY_LLM_MAX_CONCURRENCY` **plafonne**,
`FACTORY_LLM_PHASE_CONCURRENCY` (défaut 4, `Settings.llm_phase_concurrency`, 0 = illimité) **lance**.

**Fait** : helper unique `factory/llm/parallel.py` (`fan_out` — résultats **dans l'ordre
des unités**, `unit_session` — session DB par unité, `unit_limit`) branché sur les dix
sites identifiés : lots de relecture du juge, arbitrage conseil, validations de
variantes/types, pliages d'arcs et de lots, passes du juge MQM (÷3 à ÷10), sondes de
contamination, arcs de `run_translation`, vagues de `retranslate_segments`. Correctifs
révélés : journaux `llm_calls` non commités, **deadlock SQLite** (commits aux frontières
d'étape), sursignature des traductions d'un contexte précédent (une seule ligne finale
par segment), pool de connexions dimensionné (`db/engine.py`). **Stabilisation M4** :
les œuvres multi-arcs clôturent chaque run sur un **point fixe** — un re-run complet ne
re-traduit plus rien (`test_run_translation_multi_arc_reaches_fixed_point`). Les
dépendances (continuité N-1→N, rondes de réparation, pliage final) restent
séquentielles **volontairement**.

**Reprise harmonisee (02/12)** : les deux chemins partagent `resume_stabilization_order`
(tous les chapitres dans l'ordre de dependance) ; Temporal gagne un point fixe de fin de run
patche (`resume-harmonization-fixpoint`) qui revalide les arcs deja termines, et le saut de
traduction du pipeline rejoue les hashes de fenetre avant de declarer les traductions a jour.
Une reprise stable ne fait aucun appel LLM.

**Mesures d'impact non encore produites** : latence par chapitre ÷2 (R0+R2+R3), tokens
d'entrée 36 200 → < 25 000 par chapitre, couverture du canal risques (> 0 ; fenêtres à
enjeu ≥ 5 %), part du conseil < 20 % de la sortie totale, compteur de bascules de
modèles (§6).

---

## 5. Multilingue — état et décisions

**Fait** : `factory/languages.py` est le seul lieu des règles linguistiques (profils
`zh-s`, `zh-t`, `ja`, `fr`, `en` + repli `other`, `normalize_language_code`,
détection par script dominant) ; politesse en texte libre (pas d'énumération fermée) ;
nomenclature **identité** hors zh (pinyin/hépburn conditionnels) ; typographie par
profil (identité hors fr) ; résiduel et bornes de ratio **par paire** (`RATIO_BOUNDS`,
repli 0,5–3,0) ; ingestion : encodage déterministe (BOM → UTF-8 strict →
charset-normalizer borné), replis « jamais 0 chapitre » (TXT **et** EPUB), codes de
langue locaux (`en_US` → `en`), volumes (`volume_rules`) ; export : `DC:language`, `lang=`,
libellés de chapitre/glossaire par langue cible ; extension **japonais** (hepburn,
kana, revue des lectures).

**Décisions** : aucune pivot intermédiaire ; les libellés d'export (`_CHAPTER_LABEL`,
`_GLOSSARY_LABEL` dans `export/epub.py`) sont un **catalogue d'export**, pas une règle
linguistique — exemption tranchée à la règle « rien de codé en dur hors `languages.py` ».

**Ouverts** : fumée E2E non-chinoise (EN→FR puis FR→EN) ; re-pilote de coût par paire et
calibration `RATIO_BOUNDS` sur ja→fr (R8) ; translittérations dédiées arabe/cyrillique
(R4) ; mise en forme éditoriale par profil (R5).

L'attestation de coherence des donnees post-migration `0004` sur PostgreSQL (R1) est **close,
non applicable** (decision operateur du 02/12/2026) : aucune instance reelle/production du
produit n'a jamais ete deployee ; a rouvrir uniquement si une telle instance venait a exister.

---

## 6. Modèles LLM, regroupement et coûts

**Configuration retenue** (`models.yaml` **version 7** — la version 6 + le rôle de seconde chance ci-dessous) : un **écrivain** unique
(`NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL` : scène, traduction, réparation,
conseil, extraction) et un **juge petit dédié sans raisonnement** —
**`lfm2.5-8b-a1b`** (famille `lfm` ≠ `nvidia`, invariant 5 tenu). Rôles auxiliaires :
`reviewer` (relecture de nomenclature, repli `judge`), `summarizer` (pliage, thinking
coupé), `chapter_rule_generator`. Règle de **famille générale** (la famille de base
apparaît dans le nom dérivé) + garde-fous `family_conflicts` sur `judge`/`translator`
**et** `reviewer`/`analyst`. Prix réels par modèle (`pricing`), remise batch ×0.5,
budget (`FACTORY_BUDGET_USD`, pause 90 %/arrêt 100 %, état opérateur persistant).

**Options du regroupement** : O1 sondes de contamination en deux vagues — **fait** ·
O2 porte d'affinité modèle bornée en équité (`llm/affinity.py`, batch = 8, pas de
blocage en tête de file) — **fait** · O3 endpoint par modèle — **exclu** (réexamen
seulement si les autres leviers ne suffisent pas) · O4 QA groupée par lot de fenêtres —
**différé** (après mesure du pilote) · O5 règle consignée dans `models.yaml` — **fait** ·
O6 deux poids résidents permanents — **config faite**, residence GPU non applicable (aucun
hebergement LLM dans ce projet) ·
O7 écrivain unique — **fait** (variante « rôle scène » non retenue) · O8 juge petit
dédié — **fait dans le principe**, calibration ouverte.

**Gates hardware clos (non applicables)** : VRAM effective, maintien des deux poids + KV caches
et acceptation du template Nemotron (`metadata.enable_thinking`, echelle `effort_ladder`) ne
s'appliquent pas -- ce projet n'heberge aucun LLM, les modeles sont appeles par API ; ces gates
sont closes comme telles. **Restent ouverts** : calibration du juge ; metrique d'impact
« nombre de bascules » (code futur).

**Vocabulaire de raisonnement — deux dialects, un seul réglage** (23/10) : la bascule
`thinking: false` n'était envoyée qu'en `metadata.enable_thinking`, convention de
l'inférence locale (vLLM/SGLang/llama.cpp). **OpenRouter ignore ce champ** : le
juge (historique : `qwen/qwen3.8-flash`, `default_enabled: true`, remplace depuis le 02/12/2026, cf. §6.2) gardait son raisonnement —
mesuré **122 tokens de raisonnement pour 11 tokens de contenu** par appel de juge,
soit une trace non budgétée sur le rôle le plus sollicité du pipeline. Le backend
OpenRouter parle l'autre dialecte (`reasoning` : `enabled` + `effort`). La
passerelle émet désormais **les deux** (un backend qui ignore un champ inconnu ne
perd rien) : `thinking: false` est enfin opérant sur les deux backends, mesuré à
**0 token de raisonnement** côté OpenRouter, inchangeé côté local. Corollaire
découvert au passage : certains endpoints OpenRouter **exigent** le raisonnement
(« Reasoning is mandatory », 400) — la passeuse relâche alors la requête plutôt que
de faire échouer l'appel (dégradation de livraison mémorisée par modèle).

**Alerte à ne pas perdre** : changer le modèle de l'écrivain change le `spec` du rôle,
donc les clés d'idempotence → **tout le corpus traduit est invalidé et re-traduit**.
Comportement voulu (invariant 6) mais à annoncer avant le pilote 20 chapitres.

**Seconde chance sur les segments flaggés** (22/10, rôle `second_chance_translator`) :
quand le routage QA d'une fenêtre aboutirait à `flagged` (confiance < seuil, > 3
défauts mineurs, ou `MAX_REPAIR_ATTEMPTS` épuisé), une — et une seule — tentative de
re-traduction **guidée** (issues du juge + checks, mécanique ciblée de
`translation/repair.py`, jamais une réécriture libre) est offerte (exécution
**différée** et groupée en fin de run, voir ci-dessous) avec un modèle dédié
plus fort — **`unsloth/qwen3.8-27b`** (famille `qwen` ≠ `nvidia` écrivain ≠
`lfm` juge ; candidats tiers documentés : `index-translate-35b-a3b-preview`) — puis
**re-QA complet** (deux étages, passes renforcées si la fenêtre est « hard », même
règle que le flux normal). On garde le **meilleur** candidat, jamais contre le verdict
du juge (`routing.is_better` : `accepted` > `flagged` > `repair`, à décision égale le
`routing.score()` le plus haut, à stricte égalité statu quo) : si la seconde chance
n'améliore rien, le candidat initial est conservé et le flag est publié comme avant —
le flag reste une donnée de comparaison (invariant 5) et l'écran de relecture humaine
reste la sécurité (flux en deux temps inchangé).

- **Exécution différée et groupée** (23/10) : les fenêtres éligibles (gate ouvert +
  fenêtre flaggée) sont collectées pendant la traduction puis traitées en fin de run
  (`_run_second_chance_phase`, après les fenêtres et la couture, avant l'audit de
  cohérence) — un seul **lot contigu** du modèle dédié, qui n'est plus intercalé
  fenêtre par fenêtre avec le traducteur (évite les alternances de modèles, hot-swap).
  Une **garde anti-écrasement** s'applique avant toute écriture de la phase : un
  segment n'est traité que si la ligne finale publiée par la passe de traduction est
  toujours la ligne courante, encore `flagged`, sans brouillon humain en attente —
  une édition ou proposition humaine gagne toujours. Comportement assumé : le
  traducteur voit désormais l'état **pré-seconde chance** du chapitre précédent en
  continuité N-1 (avant, la tentative de N-1 était déjà appliquée).
- **Gate, jamais un défaut** : le rôle configuré **et** `FACTORY_SECOND_CHANCE=1`
  (`settings.second_chance`, off par défaut) — objectif : ablation A/B mesurable
  avant toute activation par défaut.
- **Contraintes validées au chargement** (`load_models` → `RoleConfigError`) : modèle
  ≠ modèle du traducteur ; ≠ repli de disponibilité du traducteur (le fallback est un
  repli de disponibilité, jamais un vote de qualité) ; famille ≠ famille du juge **et**
  ≠ famille du traducteur (invariant 5 — biais d'auto-préférence). Les mêmes contrôles
  sont **rapportés** par `family_conflicts` (régime avertissement) pour les configs
  en mémoire — la surcharge dev/test du fichier `.env` reste tolérée.
- **Provenance** (invariant 9) : chaque appel est journalisé sous le rôle dédié dans
  `llm_calls` ; chaque tentative est une ligne `translations` (clés
  `second_chance_key` / `second_chance_row_key`, `attempt = max + 1` comme l'édition
  humaine, lignes précédentes conservées) — la tentative **écartée** est conservée
  `superseded`, jamais publiée, avec son re-QA rattaché.
- **Compteurs** : `second_chance_used` (segments dont le texte publié vient de la
  tentative), tentatives (au plus une par fenêtre) et coût du rôle, visibles dans les
  résultats de job (`orchestration/stages.py`), le banc d'essai (`evaluation/bench.py`)
  et `BookSummary` — pour l'extrapolation de coût du pilote.
- **Avant adoption (ablation)** : rejouer la **calibration du juge**
  (`POST /api/calibrate`) sur des sorties du modèle de seconde chance (les fenêtres
  sauvées changent la distribution des candidats notés) ; puis mesurer en A/B
  (`FACTORY_SECOND_CHANCE` 0/1) : **taux de flaggés résolus sans humain**, **coût par
  segment accepté**, **score MQM en aveugle** (relecture humaine en aveugle, grille
  identique — protocole §8, piège de contamination §9).

### 6.1 Durcissements fournisseur (02/12/2026)

- **Cout** : `client.sdk_cost` prefere le cout rapporte par le fournisseur (`usage.cost`, puis
  `usage.cost_details`, puis les parametres caches du SDK), retombe sur
  `litellm.completion_cost` avec l'id fournisseur d'origine, et rend `None` si le cout est
  inconnu. Un cout inconnu laisse `llm_calls.cost_usd` a 0,0 et journalise un avertissement
  unique par run et par modele : le budget USD redevient effectif pour OpenRouter.
- **Responses** : `openai_responses` fonctionne avec `mcp==2.2.0` epingle dans
  `pyproject.toml`/`uv.lock` (litellm 1.106.3 importe `litellm.responses.mcp.*` sur ce chemin
  avant `_skip_mcp_handler`) ; `uv lock --check` passe sur 128 paquets.
- **Politique OpenRouter imposee** (decision operateur du 02/12/2026) : `llm_data_collection`
  vaut `deny` par defaut et `llm_zdr` vaut `true` par defaut. Le corps porte
  `provider.data_collection: "deny"` et `provider.zdr: true` uniquement pour l'hote exact
  `openrouter.ai` ou `*.openrouter.ai`. Les deux reglages desactives (`null` + `false`)
  n'envoient aucun bloc `provider` ; aucun backend non OpenRouter n'en recoit jamais.

### 6.2 Juge : deepseek (02/12/2026)

Le role `judge` est `deepseek/deepseek-v4.1-flash-1017` (thinking coupe) depuis le
02/12/2026. `qwen/qwen3.8-flash` est abandonne : 600-850 s de latence par appel et des
erreurs repetees pendant les campagnes du 02/12 le rendent inutilisable. La ligne du
role en base (`pilot.db`) porte le backend `bk_8257aa914bdc`, `max_token:32768` et
`output:json_schema` ; spec effectif :
`bk_8257aa914bdc:deepseek/deepseek-v4.1-flash-1017|thinking:off|max_token:32768|output:json_schema`.
Une fumee via la passerelle rend un JSON analysable en ~10,9 s pour 1,29e-05 USD.
D-M9 est satisfait : le traducteur est `z-ai/glm-5.3-flash`, deepseek est une autre
famille (garde-fou porte par l'admin, pas par le code). H8/V-9, la requalification
kappa et l'A/B seconde chance se mesurent avec ce juge ; toute mesure anterieure doit
nommer son juge. La requalification D-J19 (02/12/2026) mesure kappa dev -0,066 /
test 0,138 (barre majeure) et kappa test 0,076 avec ECE 0,715 (barre E.6 informative) ;
la garde de capacite 0,30 n'est pas franchie (**NOT ELIGIBLE**) : verdicts sous
controle humain. Les labels proxy sont traites comme reference humaine (annotateur
unique, donc aucun kappa inter-annotateurs). Item operationnel **resolu le 02/12/2026** : le
`.venv` racine avait un paquet `litellm` tronque (`litellm.__file__` valait `None`), repare
par `uv sync` puis `uv sync --reinstall-package litellm` (fichier reel, version 1.106.3 via
`importlib.metadata`, `uv run translate-factory --help` sort en 0, `pyproject.toml`/`uv.lock`
inchanges, 52 tests de configuration verts). Residual : d'autres paquets ont pu etre
silencieusement endommages, utiliser `uv sync --reinstall` si un autre composant se comporte
mal.

---

## 7. Schémas de sortie et contexte LLM (prompts `v5`)

**Défauts traités** : F1 canal risques mort (IDs de segment préfixés, `MAP_INPUT_VERSION=2`,
mesuré 3/3 notes retenues) · F2 contraintes de traduction absentes de `repair.md`
(fragment partagé `translate-constraints.md`) · F3 juge sans guide de style (guide +
résumé d'œuvre + résumé de série) · F4 alias absents de l'analyse de scène ·
F6 conseil un désaccord par appel (→ lots de 15, thinking coupé) · F7 résumé d'arc hors
`context_hash` (→ `arc_summary` + `work_summary` dans les empreintes) · F9 guide de style
en repr Python (`CONTEXT_RENDER_VERSION` = 6 aujourd'hui, 2 au moment du défaut) · F10 guide injecté dans la scène
(→ `scene_prefix`, −1 370 tok, `scene_hash` propre) · F11 fenêtre du juge non bornée
(→ lotissement dynamique par budgets de contexte/sortie, mode fixe 25 conservé pour
compatibilité) · F12 aucun plafond de sortie (`max_token` par rôle) ·
F13 transport `tools` incompatible (`output_mode: tool_call|json_schema|auto`, repli
mémorisé, dans le `spec`) · F15 verdicts faux silencieux (dé-doublonnage, plafond 200,
refus des sorties tronquées `LlmTruncatedError` + réparation).

**Fenêtrage dynamique du juge (26/10)** : le découpage ne change jamais les paragraphes
IR ni leurs IDs. Les lots d'appel sont calculés sur les limites épinglées du modèle,
le `max_token` du rôle, le prompt fixe, le source + candidat, la réserve de raisonnement
et des bornes qualité ; marges de 20 % et défauts prudents si les cartes sont muettes.
Les lots plus grands restent donc possibles sans viser la capacité maximale. Une
troncature divise tous les lots fautifs du balayage avec de nouvelles clés, sans relire
les succès déjà obtenus ; lors d'une nouvelle invocation, ceux-ci restent en cache et
les erreurs typées empêchent de rejouer un parent connu, même après une annulation plus
ancienne. L'ajout de `window_limits` ne casse pas l'idempotence des anciens manifestes
de gel. La traduction reste à fenêtre = chapitre : le repli analyse/traduction d'un
chapitre techniquement trop grand est explicitement un chantier séparé. La qualité du
fenêtrage dynamique doit être validée en A/B contre 25 fixe sur le corpus réel (MQM,
omissions, réparations, coût, latence) avant de régler davantage ses bornes. Le passage
du défaut au mode dynamique change les clés de juge : le re-jugement initial des fenêtres
reprises après déploiement est un coût annoncé avant le pilote, et un run ne doit pas
mélanger d'anciens et nouveaux workers.

**Volontairement non corrigés** : F5 noyau de bible top-50 global (assumé) · F8 préfixe
re-payé sans cache (contrainte backend : ne jamais simuler, surveiller
`prompt_tokens_details`) · F14 `maxItems` ignorés par le décodeur (sans objet).

**Recommandations** : R0–R7, R9–R15 implémentées (détail : F ci-dessus) ; R8 (conditionner
le noyau de bible à la fenêtre) = F5 assumé. Écarts d'implémentation assumés : lots de
conseil 15 + thinking coupé (R3 proposait 20–40 + effort réduit), plafonds de sortie
au-dessus des tailles mesurées (R5).

**Versions actuelles** : `prompts_version = "v5"` (v1-v4 figés, chaque bump invalide
les clés, invariant 6), `CONTEXT_RENDER_VERSION = 6`, `MAP_INPUT_VERSION = 2`,
`STYLE_INPUT_VERSION = 3` (ajout du guide hérité de série).

**Mesures de validation à produire** (protocole du rapport source §10) : latence/chapitre
÷2, tokens d'entrée < 25 000, canal risques > 0, part du conseil < 20 %.

---

## 8. Webui — parité des actions

Toutes les actions métier sont pilotables depuis la webui (inventaire mis à jour le
22/10, au-delà du rapport de parité d'origine) : import d'œuvre asynchrone (upload
TXT/EPUB, `chapter_regex`, rapport d'ingestion), pilotage du pipeline (pause/reprise/
arrêt dur/relance, SSE, progression fine, options avancées), **pipeline complet en un
clic** (22/10 : enchaînement incrémental, arrêt à la première erreur, « Arrêter et
lancer » sur job actif), bible éditable complète (5 familles, régime versionné, verrou
optimiste, invalidation), relecture bilingue (édition humaine, re-traduction ciblée),
audit/invalidation, export + téléchargements confinés, évaluation (bench, calibration, onglet
« Sondes » livre le 02/12 : rapports `artifacts/probes` en lecture seule, ecriture protegee
contre l'ecrasement silencieux - refus par defaut d'un rapport existant, remplacement explicite
par `--force`, ecriture atomique et contrat de chemin inchange), provenance (journal d'appels, payloads, manifestes de run), budget
(badges, pause/resume/stop), séries (relations, héritage), archivage/purge, comptes et
sessions, santé système, aide contextuelle intégrale (mode « mots simples », guide,
dialogues de conséquences), interface anglaise + ajout de langues à la demande par le modèle.

**Refonte UI/UX (W9, 22/10)** : la webui a été repensée de bout en bout (design
system à jetons, shell à rail latéral, onglets par œuvre, fiche œuvre = vue pipeline
unifiée où chaque étape porte son job et ses commandes), **sans perte de fonctionnalité**
(inventaire exhaustif, déplacements listés). Décisions, diagnostic et écran par écran :
`docs/rapport-ui.md`. Les descriptions d'écrans de `docs/plan-webui.md` §4 sont
supersédées par ce rapport ; les jalons W1–W8 restent la référence fonctionnelle.

**Hors UI assumé** *(supersédé le 25/10)* : la modification de la conf LLM était
hors UI (`.env`/`models.yaml` source de vérité) — la **migration LiteLLM**
(`docs/plan-migration-litellm.md`, D-M1) a basculé la conf (backends, modèles,
rôles, réglages) **en base**, éditée par la partie admin de la webui (écran
« Modèles ») ; monitoring fin du worker Temporal
(affaire de déploiement ; `/api/system/health` couvre la base par `SELECT 1`, Temporal
par un RPC de santé borné et chaque backend LLM configuré par une sonde HTTP — toute
réponse, y compris 401, prouve la joignabilité ; états `ok`/`down`/`not_configured`
distincts, voir D-W5).

---

## 9. Contradictions tranchées par cette fusion

| # | Contradiction | Arbitrage |
|---|---|---|
| 1 | Modèle du juge : `translategemma-4b` (20/10) vs `lfm2.5-8b-a1b` (21/10) | **`lfm2.5-8b-a1b`** (état actuel) ; les commentaires `models.yaml` mentionnant « gemma »/« 4B » étaient à corriger — sans objet depuis la suppression du fichier (25/10, D-M29) |
| 2 | Compteurs de tests : 179 / 237 / 430 / 628 / 710 / 750 / 766 / 791 / 921 | Instantanés datés ; **un seul compteur faisant foi : 964 (22/10)** |
| 3 | Version de prompts : `v2` (multilingue) vs `v3` (sota) | **`v5`** (actuel) ; historique v1->v5 = autant d'invalidations |
| 4 | `address_forms` annoncé dans `prompts/v2/extract.json` | Faux : champ dans `v3`/`v4`/`v5` uniquement - corrigé |
| 5 | Étape 5 « tests QA » cochée et non cochée (multilingue) | **Fait** (`test_cjk_residual_*`, `test_ratio_calibrated_*`, `test_tu_vous_*`) |
| 6 | `A4` bornes 0,4–4,0 vs `RATIO_BOUNDS` 0,5–3,0 | Bornes **recalibrées par paire** (`A4`), repli 0,5–3,0 (`RATIO_BOUNDS`) |
| 7 | Audit : « seuls typographie et politeness pilotés par profil » | Faux dès le 16/10 (résiduels, ratios, nomenclature, titres…) — généralisation actée |
| 8 | Stratification « segment-à-segment » (audit) vs « fenêtre contiguë » (bench) | **Fenêtre contiguë assumée** pour préserver la continuité (invariant 3) |
| 9 | `entity_id` « inchangé » (multilingue) vs hachage compact (C1.1) | Hachage compact **introduit par C1.1** (18/10), donc inchangé *depuis* — pas de contradiction |
| 10 | « Rien de codé en dur hors `languages.py` » vs libellés EPUB | **Exemption tranchée** : catalogue d'export, pas règle linguistique |
| 11 | Parité webui : tableau « manques » vs §8 « W6 exécuté » | Le tableau décrivait l'**avant** ; aplani ici (§8) |
| 12 | `models.yaml` `version: 4` (20/10) vs `5` (21/10) | **`version: 6`** (actuelle) |
| 13 | Comptes de tests du rapport d'audit « 179 » présentés comme couvrant M2 | Ne couvrent que M0–M1 ; M2 ajouté le même jour — confusion levée |

---

## 10. Points ouverts consolidés

### A. Code

1. C3.1 refine source-ancré · 2. C3.2 exemplaires de style · 3. C3.3 métriques
littéraires + seuil de péremption · 4. C3.4 enrichissement fin d'arc des fiches ·
5. QE de triage (cascade qualité/effort) — **repris par `docs/plan.md` §5/J9** (décision écrite
« intégrer ou écarter » ; C3.4 fusionné avec D-9, la péremption de C3.3 avec G-2) ·
6. ~~B5 résiduel~~ **clos** par N3 (revue à couverture complète, collisions résolues) ·
7. Mesures de validation chiffrées (§4 et §7) · 8. Métrique de bascules
de modèles · 9. ~~Harmonisation de la reprise CLI (point fixe) vs Temporal~~ **close** le
02/12 (plan partage, point fixe Temporal patche) ·
10. Séries hors MVP : audit de dérive inter-ouvrages, « contexte série » dans les
prompts (`v5`), vue groupe, export glossaire hérité · 11. Correctifs de doc/code
mineurs : commentaires `models.yaml` (« gemma », « 4B ») — **clos** : fichier
supprimé le 25/10 (D-M29), configuration uniquement en webui.

### B. Étapes opérateur (hors code — un seul endroit)

1. **Calibration du juge** : jeu annoté ≥ 30 segments (objectif 200), aveugle, sur une
œuvre **témoin peu diffusée** → `factory calibrate` / `POST /api/calibrate` →
ajuster `CONFIDENCE_THRESHOLD`.
2. **Pilote de coût 20 chapitres** (`bench --witness`, tarifs réels) → extrapolation à
l'échelle ; **annoncer l'invalidation/re-traduction complète** avant (changement de `spec`).
3. **Fumée E2E non-chinoise** : EN→FR puis FR→EN.
4. **Re-pilote de coût par paire** (R8) + calibration `RATIO_BOUNDS` sur ja→fr.
5. **Attestation R1** : coherence des donnees existantes apres migration `0004` sur PostgreSQL --
   **close, non applicable** (decision operateur du 02/12/2026) : aucune instance reelle/production
   du produit n'a jamais ete deployee, donc aucune base PostgreSQL ne porte de donnees historiques
   au niveau `0004` ; a rouvrir uniquement si une telle instance venait a exister.
6. **Sauvegarde** : scripts `backup_db.sh`/`restore_db.sh` livres (dry-run, validation du dump,
   garde de base non vide) et procedure documentee ; **exercice de restauration execute le
   02/12/2026** sur une instance PostgreSQL 16 jetable (`postgres:16-alpine`, supprimee ensuite) :
   dump custom de 96 Ko avec mot de passe masque, restauration a l'identique dans une cible vide
   avec comptes coeur identiques et `alembic_version` = `0029`, refus sans `--force`, succes avec
   `--force` ; ecart assume : shim `docker exec` car l'hote `ai` n'a pas de `postgresql-client`
   systeme.
7. **Gates hardware** : VRAM, residence des deux poids + KV caches, template Nemotron --
   **non applicables et clos** (aucun hebergement LLM dans ce projet) ; seule la metrique de
   bascules reste un element de code futur.

### C. Suivi continu (à cocher à chaque jalon)

Dérive stylistique sur échantillons relus · bornes de ratio par paire · translittérations
(R4) · typographie éditoriale par profil (R5) · limites de débit fournisseur (RPM/TPM,
backoff, repli) · **limiteur applicatif d'appels par seconde par backend** (intervalle
minimal strict, global 1 appel/s avec surcharge nullable par backend, partagé par les
passerelles d'un processus ; les retries applicatifs franchissent la porte) · modèle épinglé
dans le manifeste, alerte sur changement en cours de
run · qualité de la pré-pass (collisions résiduelles = 0) · points assumés à ne pas
réouvrir sans raison : F5 (noyau top-50 global), F8 (cache préfixe = contrainte
backend), F14 (sans objet), O3/O4 (différés volontairement).

---

## 11. Sources fusionnées (historique)

| Document | Date | Contenu apporté | Destin |
|---|---|---|---|
| `rapport-audit-sota.md` | 18/10 | écarts A–F vs SOTA, plan C1–C3, « ne pas y toucher » | §2, §3 |
| `rapport-multilingue.md` | 16/10 | généralisation source→cible, décisions politeness/nomenclature/typo | §5 |
| `rapport-parallelisation-llm.md` | 20/10 | inventaire des boucles, `fan_out`, stabilisation M4 | §4 |
| `rapport-parite-webui.md` | 18/10 | parité CLI↔webui, phasage W6–W7 | §8 |
| `rapport-regroupement-modeles.md` | 20/10 | options O1–O8, porte d'affinité, configuration écrivain/juge | §6 |
| `rapport-schemas-et-contexte-llm.md` | 21/10 | défauts F1–F15, recommandations R0–R15, N1–N4, mesures | §7 |
| `CHECKLIST-sota.md` | 18/10 | suivi C1–C3 + correctifs mineurs | `CHECKLIST.md` |
| `CHECKLIST-multilingue.md` | 16/10 | étapes 1–7 + extension ja + risques R1–R8 | `CHECKLIST.md` |
| `CHECKLIST.md` (journal) | 15–22/10 | jalons M0–M7, W1–W8, séries, incidents | `CHECKLIST.md` |
| `STATUS_M1/M2/M3.md` | 15/10 | notes de reprise par jalon | absorbées |
| `STATUS_AUDIT.md` | 18/10 | note de reprise audit SOTA | absorbée |
| `STATUS_multilingue.md` | 16/10 | note de reprise multilingue | absorbée |

Rapports et checklists sources **supprimés** après fusion (22/10) ; les références de
code et de doc pointent désormais vers ce fichier. Restent inchangés (documents de
conception, non fusionnés) : `architecture.md`, `implementation-plan.md`, `plan-webui.md`,
`plan-ingestion-txt.md`, `deployment.md`.
