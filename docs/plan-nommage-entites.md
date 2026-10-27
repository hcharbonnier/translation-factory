# Plan — Nommage des entités : décision explicite, contextuelle et auditée (toute paire de langues)

**Date** : 26/10/2026 · **Statut** : **en cours** — `N1`, `N2`, `N3`, `N4`, `N5`,
`N6` et `N7` livrés le 27/10 (rôle `namer`, `prepass/naming.py`, bascule `prompts/v5` ;
revue à couverture complète, routage par risque `needs_council`, résolution des
collisions ; cohérence des entités composées, `prepass/composition.py` ; colonne
`term_decisions.confidence`, migration `0020` ; commande `rename-entities`,
`bible/rename.py` + job `rename` ; webui : colonnes stratégie/confiance, filtres,
indicateur non décidées, actions en masse — ratification des propositions, nommage
des non décidées (`scope="undecided"`), bouton replis identité — et rôle `namer`
avec carte-guide + repli `analyst` affiché) ; `N8`/`N9` livrés le 27/10 (docs :
architecture §6 en trois niveaux, rapport D-N1…D-N9, AGENTS invariant 2 +
table des rôles, carte-guide `namer` à l'annexe 2 du plan LiteLLM ; N9 = la
bascule `prompts/v5` était déjà faite avec N2).
**Problème** : sur une source à alphabet latin (ex. en→fr), 100 % des décisions de
la bible v1 portent « Romanisation non nécessaire : la forme source est conservée
telle quelle. » ; seule une minorité est révisée en v2 par le conseil. Le juge, la
QA déterministe et le traducteur appliquent ensuite cette non-décision comme une
**terminologie obligatoire** (« Lake Rusty » ne peut pas devenir « Lac Rouillé »).
**Rappel de portée** : le pipeline traduit de **toute langue vers toute langue**
(`factory/languages.py` est le point d'extension par profil) — aucun correctif ne
peut être biaisé vers zh→fr ni coder en dur une table par paire.

---

## 1. Constat

Chaîne actuelle (pré-passe, étape 4 « nomenclature », puis étape 6 « revue ») :

1. `prepass/nomenclature.py:161-171` (`decide`) — selon `LanguageProfile.nomenclature` :
   `pinyin` (zh) et `hepburn` (ja) produisent une romanisation ; **tout autre profil**
   (`en`, `fr`, `other`, `languages.py:508/528/550`) renvoie `target_form =
   canonical_form`, stratégie « identité ». Le même repli s'applique à **toutes** les
   entités, tous types confondus.
2. `nomenclature.persist_decisions` écrit ce repli en **v1 `TermDecision`**
   (`auteur="nomenclature"`) comme n'importe quelle décision. Dès lors, l'invariant 2
   le rend obligatoire : bloc `ENTITÉS PRÉSENTES (terminologie obligatoire)`
   (`context/assembler.py:518-533`), noyau de bible, juge (axe MQM `terminology`,
   `prompts/v4/judge.md:13`), `check_names` (`qa/deterministic.py:155-212`), audit
   d'arc.
3. `prepass/review.py` ne relit que `TOP_N = 200` entités (lignes 33, 176) ; seuls
   les verdicts `agree=false` **avec** forme proposée vont au conseil (ligne 185) ;
   le relecteur reçoit la justification de repli (`_decisions_payload`, 135-145),
   qui se lit comme un choix motivé, et son prompt n'a aucune note pour le cas
   identité (seulement `hepburn_note`, lignes 57-75).

L'`architecture.md` §6 (« Règles de nomenclature par défaut ») prévoyait pourtant des
règles **par type d'entité** (personnes / lieux = nom propre + générique traduit /
sectes, techniques, objets = traduction sémantique). Seule l'implémentation zh les
respecte ; la généralisation multilingue (16/10, `rapport.md` §« généralisation ») a
aplati tout le reste en « identité ».

## 2. Causes racines (classées)

| # | Cause | Effet | Preuve |
|---|---|---|---|
| N1 | Une **non-décision** est persistée comme une décision (`target_form` non nul) | la conservation devient une terminologie **obligatoire** sans que personne l'ait tranchée | `nomenclature.py:165-171`, `persist_decisions:211-241` |
| N2 | « Quelle romanisation ? » (mécanique) et « faut-il traduire ? » (éditorial) sont confondues | un toponyme descriptif (« Lake Rusty ») reçoit la même règle qu'un nom de personne | `decide()` : un seul repli pour tous les types |
| N3 | Revue limitée au top 200 par fréquence | la longue traîne n'est **jamais** relue | `review.py:176`, CHECKLIST B5 résiduel |
| N4 | Revue par vote seul, sans critère explicite ni routage par risque | un relecteur d'accord (position défendable pour un nom propre) suffit à figer la v1 | `review.py:185`, `_judge_system_prompt:57-75` |
| N5 | Biais d'acquiescement : la justification de repli est présentée au relecteur | « forme source conservée » lu comme un choix délibéré | `_decisions_payload:141-142` |
| N6 | Aucune cohérence entre entités **composées** (« Lake Rusty », « Rusty Lake Tavern ») | formes cibles divergentes pour une même racine | pas de contrôle de racine commune |

## 3. Décisions

- **D-N1** : **une décision n'est écrite que si elle a été tranchée.** Le repli
  « identité » n'est plus jamais persisté en v1 ; une entité sans règle déterministe
  est **non décidée** (`(non décidé)` : déjà géré en aval, `assembler.py:525`, et
  `check_names` saute les entités sans décision, `deterministic.py:182`).
- **D-N2** : trois niveaux **explicitement séparés** :
  1. *mécanique* (translittération déterministe par profil source : pinyin, Hepburn,
     aucune) → produit une `forme_mecanique` **indicative**, jamais une décision ;
  2. *éditorial* (conserver / traduire / translittérer / hybride) → décision LLM,
     contextuelle, par lots, rôle `namer` ;
  3. *contrôle* (relecture croisée + conseil) → routage par risque.
- **D-N3** : le `namer` **propose et justifie** ; il ne détecte jamais les entités
  au runtime (invariant 3 : Aho-Corasick sur la table d'alias, inchangé) et ne
  voit que des **IDs stables et des extraits référencés par ID de segment**
  (invariant 1).
- **D-N4** : aucune table ni règle par paire de langues dans le code. Les principes
  de nommage vivent dans un **prompt versionné** (`prompts/v5/namer.md`), paramétré
  par `__SOURCE_LANGUAGE__` / `__TARGET_LANGUAGE__` ; les profils de langue ne
  portent que la **translittération mécanique** (déjà le cas).
- **D-N5** : la conservation (« keep ») est un **choix tracé** :
  `strategie="keep"`, justification réelle, `auteur="namer"`, confiance. Elle n'est
  plus un défaut silencieux.
- **D-N6** : revue **à couverture complète** et **routage par risque** (même logique
  que le routage QA de l'invariant 5) : un `keep` sur un type « commun », une
  confiance basse ou une collision va au conseil **même si le relecteur est
  d'accord**.
- **D-N7** : cohérence des entités composées vérifiée **mécaniquement** (alias inclus
  par sous-chaîne, via la table d'alias existante), signalée au relecteur ; jamais
  de réécriture automatique.
- **D-N8** : provenance complète (invariant 9) : `namer` dans `llm_calls`, version de
  prompt, version de bible, clé d'idempotence calculée sur **IDs + versions**, jamais
  sur du texte brut (invariants 1 et 6). Les lignes `human` et `inherited` ne sont
  **jamais** re-tranchées.
- **D-N9** : le rôle `namer` est **optionnel** avec repli `analyst` (même précédent
  que `reviewer`→`judge` et `summarizer`→`analyst`, `prepass/pipeline.py:127,135`) :
  aucune configuration existante n'est cassée (« 9 rôles affectés » reste vrai).

## 4. Travail

### N1 — Ne plus persister de non-décision (D-N1, N1)

`src/factory/prepass/nomenclature.py` :

1. `NomenclatureDecision` devient `NomenclatureProposal` (alias conservé pour les
   imports existants le temps de la migration) avec `target_form: str | None`,
   `mechanical_form: str | None`, `strategie: str | None`.
2. `decide()` :
   - profil `pinyin` / `hepburn` : comportement actuel **conservé** (déterministe,
     testé) mais la forme produite alimente aussi `mechanical_form` ;
   - profil `identity` : renvoie `target_form=None`, `mechanical_form=None`
     (**plus de repli « identité »**).
3. `persist_decisions` : ne persiste que les propositions à `target_form` non nul
   (idempotence inchangée : `(entity_id, version=1)`).
4. Constante `IDENTITY_STRATEGY = "identité"` conservée **uniquement** pour la
   lecture des anciennes bibles (migration, N8).

`src/factory/prepass/pipeline.py` : l'étape 4 chaîne `build_decisions` →
`persist_decisions` → **`name_entities`** (N2) → revue (N4).

### N2 — Le rôle `namer` (D-N2 niveau 2, D-N3, D-N4, D-N5, D-N9)

**Schémas** (`src/factory/models/prepass.py`) :

```python
NamingStrategy = Literal["keep", "translate", "transliterate", "hybrid"]

class NamingDecision(BaseModel):
    entity_id: str                 # ID stable (invariant 1), jamais le texte
    strategie: NamingStrategy
    target_form: str               # forme décidée (peut égaler la source si keep)
    short_form: str | None = None  # forme courte optionnelle (bible)
    confidence: float = Field(ge=0.0, le=1.0)
    justification: str             # rédigée dans la langue cible

class NamingBatch(BaseModel):
    decisions: list[NamingDecision] = Field(default_factory=list)
```

**Module** `src/factory/prepass/naming.py` (nouveau) :

1. `NAMING_PROMPT_FILE = "namer.md"`, `load_namer_prompt(prompts_dir, version)`,
   `format_namer_prompt(text, source, target)` — même convention que
   `map.load_extract_prompt` / `format_extract_prompt`.
2. `select_unnamed(entities, decided_ids)` : entités **sans** décision (ni `human`,
   ni `inherited`, ni mécanique déjà tranchée), triées par fréquence décroissante.
3. `build_naming_payload(batch, bible_context)` — par entité : `entity_id`, forme
   canonique, `type`, fréquence, première apparition, `mechanical_form`,
   **2 à 3 extraits d'occurrence** (`segment_id` + texte source court, pris
   déterministiquement : premières occurrences par ordre de segment), alias connus.
   En tête du lot : résumé d'œuvre (fold des résumés d'arc), guide de style,
   décisions déjà arrêtées du lot précédent (cohérence), décisions héritées de série.
4. `name_entities(gateway, session, work, entities, *, prompt_version, model,
   progress, session_factory, concurrency)` : lots de `NAMING_CHUNK = 30`
   (`fan_out` / `unit_session`, comme `review._review`), appel
   `gateway.complete(role="namer" | "analyst", schema=NamingBatch, temperature=0.0)`,
   clé d'idempotence `idempotency_key("naming", work.id, f"b{lot}.{digest_ids}",
   prompt_version, model)` où `digest_ids` est le hash des `entity_id` + version de
   format d'entrée (`NAMING_INPUT_VERSION`), **jamais** du texte.
5. **Ordre déterministe** : lots dans l'ordre de fréquence ; les décisions d'un lot
   alimentent le suivant seulement via un **résumé borné** des formes déjà arrêtées
   (pas de dépendance séquentielle stricte : le lot N+1 reçoit les décisions des
   lots ≤ N−1, ce qui préserve le parallélisme par paires de lots ; documenter la
   fenêtre).
6. Validation mécanique de la sortie avant persistance : `entity_id` connu, `target_form`
   non vide, pas de collision exacte avec une autre entité du lot (sinon renvoi au
   relecteur comme collision), `confidence` bornée. Une entité absente de la réponse
   reste **non décidée** (dégradation sûre, jamais d'entité perdue).
7. Persistance : `TermDecision(auteur="namer", version=1, strategie=…,
   justification=…)`. La confiance est portée dans `justification` sous forme
   structurée **ou** dans une colonne dédiée (cf. N7) — arbitrage ci-dessous.
8. **Hors périmètre du `namer`** (jamais re-tranché) : entités ayant déjà une
   décision `human`, `inherited` ou issue d'une règle déterministe (pinyin/Hepburn
   sur tables connues).

**Prompt** `prompts/v5/namer.md` (copie de `prompts/v4/*` + nouveau fichier ;
`Settings.prompts_version` passe à `"v5"`, voir N9). Principes **indépendants des
langues** (D-N4), encodés en texte, pas en code :

- noms de personnes : conservés ou translittérés selon la convention de la langue
  cible pour le script source ; jamais traduits sauf surnom descriptif ;
- toponymes composés (nom propre + générique) : garder le nom propre, rendre le
  générique ;
- noms communs (factions, techniques, objets, titres, lieux descriptifs) : traduction
  sémantique **stable**, une seule forme, forme courte optionnelle ;
- cohérence : formes cibles compatibles entre entités composées partageant une racine ;
- `keep` n'est jamais un repli : il doit être justifié (nom propre sans équivalent,
  usage établi dans la langue cible) ;
- `confidence` honnête ; en cas de doute réel, baisser la confiance plutôt que
  trancher ;
- sortie JSON conforme au schéma, justification dans la langue cible.

**Rôle** :
- `llm/config_store.py` : ajouter `"namer"` à `KNOWN_ROLES` ; il n'entre **pas** dans
  les rôles requis pour déclarer la configuration « prête » (repli `analyst`).
- `docs/plan-migration-litellm.md` annexe 2 : carte-guide du rôle `namer`
  (qualités : connaissance culturelle/éditoriale de la paire, fiabilité de sortie
  structurée, long contexte ; thinking **effort moyen** — décision de nommage, volume
  faible, impact global ; note : une mauvaise décision se propage sur toute l'œuvre,
  budget qualité justifié).
- `prepass/pipeline.py` : `namer_role = "namer" if "namer" in models.roles else
  "analyst"` ; `namer_model = models.get(namer_role).spec` entre dans les clés
  d'idempotence.

### N3 — Relecture croisée à couverture complète (D-N6, N3, N4, N5)

> **Livré le 27/10** — écarts assumés par rapport à la spécification initiale : la
> confiance voyage comme **donnée** de `NomenclatureDecision` (champ `confidence`,
> `None` pour une décision mécanique) et, côté persistance, dans la justification
> structurée du namer jusqu'à la colonne dédiée (N5, migration `0020`) — la reprise
> la relit déterministement (`_confidence_from_justification`) ; `mechanical_form`
> n'est plus remplie implicitement : elle vaut la forme produite pour une décision
> mécanique, `None` pour une décision éditoriale ; les messages de progression
> deviennent « arbitrage du conseil » (points, plus seulement désaccords) et le lot
> du conseil ouvre par « Points à trancher : » ; une décision `human` (en plus
> d'`inherited`) n'est jamais relue. Preuve : `tests/unit/test_review.py`,
> `tests/integration/test_prepass_pipeline.py::test_prepass_never_retranches_human_or_inherited`.

`src/factory/prepass/review.py` :

1. **Couverture** : `TOP_N` cesse d'être un plafond. `review_decisions` relit **toutes**
   les décisions non `human`/`inherited`, par lots de `JUDGE_CHUNK`, par ordre de
   fréquence ; `TOP_N` ne sert plus qu'à ordonner la priorité de progression et de
   budget (borne de coût configurable : `Settings.review_max_decisions`, défaut
   illimité, affichée dans la progression).
2. **Payload relecteur** (`_decisions_payload`) : ajoute `strategie`, `confidence`,
   `mechanical_form`, et **retire** toute justification de repli (il n'y en a plus,
   cf. N1). La justification du `namer` reste fournie (c'est un vrai raisonnement).
3. **Critères explicites** dans `_judge_system_prompt` (indépendants de la langue,
   rédigés dans le prompt versionné) : (a) `keep` sur un nom commun ou un toponyme
   descriptif = signal d'alerte à challenger ; (b) cohérence entre entités
   composées ; (c) collisions ; (d) forme courte cohérente ; (e) pour un profil
   romanisé (Hepburn…), vérifier la forme mécanique (note existante conservée).
4. **Routage par risque** (nouvelle fonction pure `needs_council(verdict, decision)`) :
   le conseil est saisi si (i) le relecteur est en désaccord **avec** forme proposée
   (comportement actuel), **ou** (ii) `strategie == "keep"` sur un type
   `{faction, technique, item, title, place}` **et** le relecteur n'a pas confirmé
   explicitement (champ `confirm_keep: bool`), **ou** (iii) `confidence < τ`
   (`Settings.naming_confidence_threshold`, défaut 0.6, **fixé avant mesure**), **ou**
   (iv) l'entité est dans une collision résiduelle.
5. **Collisions** : résolution et non plus seul signalement (B5 résiduel) — le conseil
   reçoit les collisions comme désaccords à trancher ; `remaining_collisions` ne
   contient plus que les cas que le conseil laisse volontairement identiques
   (justifiés).
6. `ReviewVerdict` : ajouter `confirm_keep: bool = False` (compatibilité : défaut
   `False` → sans effet pour les anciens tests).
7. Idempotence : `_decisions_digest` inclut `strategie` et `confidence` (invariant 6).

### N4 — Cohérence des entités composées (D-N7, N6)

> **Livré le 27/10** — `src/factory/prepass/composition.py` (pur, sans LLM) :
> `find_composites(aliases, source_language)` réutilise `AliasIndex`
> (Aho-Corasick, invariant 3) sur la table d'alias du périmètre relu
> (formes canoniques + alias, même matière que `naming._occurrences`),
> frontières de mots du profil **source** (`term_rules.word_boundaries`),
> liens dédupliqués triés `(entity_long, entity_short, alias_long,
> alias_short)` ; `check_composite_consistency(links, target_forms,
> target_language)` compare en espace normalisé `qa.term_check` —
> `MatchMode.INFLECTABLE` (normalize + flexions du profil cible) puis repli
> `MatchMode.PREFERRED` (fold, diacritiques/séparateurs), frontières de
> mots du profil cible (« Art » happé au milieu de « partage » refusé) ; un
> côté sans forme cible n'est pas comparable, pas de signalement.
> Injection **par ID** : section « Incohérences d'entités composées
> détectées » dans le message relecteur (avant « Décisions à relire »,
> uniquement quand le lot est concerné) ; motif **(v)** « incohérence
> d'entité composée » dans `needs_council` sur l'**entité englobante**
> même d'accord (verdict neutre synthétisé si la décision est omise) ;
> `composite_with` au point du conseil (composante : ID, forme canonique,
> forme cible, alias impliqués). Jamais de réécriture automatique : non
> tranché ⇒ `remaining_composite_issues` → bilan
> `PrepassResult.composite_issue_count` (jobs `prepass`, CLI). Écarts
> assumés : routage de la **seule entité englobante** (la composante garde
> ses verdicts propres, le désaccord historique la couvre) ; comparaison
> limitée au périmètre relu — une composante `human`/`inherited` n'est pas
> re-tranchée (D-N8), donc pas de forme à comparer. Idempotence
> (invariant 6) : la table d'alias ne fait pas partie de l'empreinte des
> décisions — `_composite_digest` (version `COMPOSITE_INPUT_VERSION`) entre
> dans la clé du lot ; l'ajout du suffixe change les clés relecteur : une
> œuvre pré-N4 rejoue sa relecture une fois (voie normale). Preuve :
> `tests/unit/test_composition.py` (13 : contenance, frontières latines/CJK
> via `term_rules`, variantes internes et égalités exclues, déterminisme,
> normalize/fold/flexions, frontières cible, côté non décidé, rendu par ID),
> `tests/unit/test_review.py` (injection par ID, routage motif unique,
> correction cohérente, résiduel visible, composé cohérent ni injecté ni
> routé, empreinte dans la clé).

`src/factory/prepass/composition.py` (nouveau, **pur, sans LLM**) :

1. `find_composites(bible_aliases) -> list[CompositeLink]` : pour chaque alias long
   contenant (frontières de mots du profil **source**, `term_rules`) l'alias d'une autre
   entité, un lien `(entity_long, entity_short, alias_long, alias_short)`. Réutilise
   `AliasIndex` (Aho-Corasick) — pas de vectoriel (AGENTS.md).
2. `check_composite_consistency(links, decisions) -> list[CompositeIssue]` : signale les
   cas où `target_form(long)` ne contient pas `target_form(short)` (comparaison
   normalisée via `qa.term_check.normalize/fold`).
3. Injection : les `CompositeIssue` sont fournis (par ID) au relecteur (N3) et au
   conseil ; aucune correction automatique.
4. Contrôle de QA : `qa/deterministic.py` n'est **pas** modifié (le check est
   amont, sur la bible, pas sur le texte traduit).

### N5 — Provenance, schéma et migration légère (D-N8)

> **Livré le 27/10** — la colonne `confidence FLOAT NULL` (migration
> Alembic `0020_term_decision_confidence`, nullable, sans backfill) porte la
> confiance déclarée du namer **plutôt que** sa sérialisation dans la
> justification : `_decision_row` n'écrit plus le marqueur « Confiance : … » (la
> justification redevient le raisonnement seul ; le retrait du marqueur change
> l'empreinte `_decisions_digest` → la relecture rejoue une fois, voie normale
> d'invalidation). Écart assumé : `_confidence_from_justification` **reste** en
> repli de reprise dans `stored_naming_decisions` quand la colonne est `NULL` —
> les lignes du namer persistées entre N3 et la migration gardent leur
> routage par risque, jamais re-tranchées (il aurait fallu supprimer l'historique
> pour s'en passer). Écrite par le namer et **copiée à l'héritage**
> (`inherit._copy_decisions`, provenance complète) ; `NULL` pour les décisions
> mécaniques, les corrections du conseil et les éditions humaines. Exposée dans
> `Bible.TermDecision`, `web/schemas.DecisionVersionOut` (contrat API) et le
> diff de versions (`DIFF_FIELDS`) ; le manifeste de run portait déjà le spec
> effectif du namer (`config.naming`) depuis N2. Preuve :
> `tests/unit/test_naming.py`, `tests/unit/test_nomenclature.py`,
> `tests/unit/test_bible_families_persist.py`,
> `tests/unit/test_series_inheritance.py`, `tests/web/test_bible.py`.

- `models/bible.py` : documenter `auteur` ∈ `nomenclature | namer | review | council |
  human | inherited` (commentaire ligne 63, aucun changement de colonne).
- Confiance : **arbitrage** — ajouter une colonne `confidence FLOAT NULL` sur
  `term_decisions` (migration Alembic `0020_term_decision_confidence`, nullable,
  sans backfill) plutôt que de la sérialiser dans `justification` : la webui trie et
  filtre dessus, et les lecteurs de provenance restent simples. `Bible.TermDecision`
  et `web/schemas` exposent `confidence: float | None`.
- `strategie` est déjà une colonne : valeurs possibles `keep | translate |
  transliterate | hybrid` (namer) en plus des libellés historiques (nomenclature).
- Journal : chaque appel `namer` passe par `gateway.complete(...)` (donc
  `llm_calls` : rôle, modèle, `prompt_version`, coût, latence — convention AGENTS.md).
- Manifeste de run (`_manifest_fields`, `prepass/pipeline.py:410`) : ajouter le spec
  effectif du `namer` et la version de prompt.
- Ablation : `strategie`/`auteur` permettent de comparer « mécanique seule » /
  « + namer » / « + council » sur le pilote.

### N6 — Webui (parité avec `rapport-ui.md`)

- Écran Bible : colonne **stratégie**, colonne **confiance** (tri croissant), filtre
  « non décidé » / « keep » / « auteur » ; indicateur d'en-tête « N entités non
  décidées ».
- Action en masse « appliquer les formes proposées » (édition `auteur="human"`,
  invalidation via `bible/edit.py` — invariant 6) et « relancer le nommage sur les
  non décidées » (rejoue **uniquement** les lignes non `human`/`inherited`).
- Écran Modèles : rôle `namer` avec sa carte-guide, optionnel, repli `analyst`
  affiché.
- i18n : clés `bible.naming.*`, `bible.undecided.*`, `models.role.namer.*` dans
  `locales/parts/*.en.json` (anglais = langue source, traduit par le modèle configuré,
  cf. AGENTS.md).

> **Livrée le 27/10 (tranche 7).** Écran Bible : colonnes stratégie + confiance
> (tri par clic, croissant d'abord — les propositions les moins sûres en
> tête, confiances inconnues en fin de liste), filtre par décision (non
> décidées / stratégie `keep` / auteur namer·council·human·inherited·
> nomenclature), indicateur « N entités non décidées » sous le résumé de
> bible. Action en masse « appliquer les formes proposées » : les
> propositions sont les décisions namer **courantes** (D-N3) ; les ratifier
> écrit une v+1 `auteur="human"` **formes inchangées** (confiance `NULL`,
> N5) via `bible/edit.py::apply_proposals` — verrou optimiste **par entité**
> sur le snapshot (une proposition modifiée entre-temps est écartée, jamais
> un échec global), invalidation partagée `_apply_edit`, journal
> `bible.proposals_apply` ; `GET /bible/proposals` (aperçu sans écriture) +
> `POST /bible/proposals/apply`. Action en masse « relancer le nommage sur
> les non décidées » : job `rename` avec `params.scope="undecided"` —
> `bible/rename.py::undecided_selection` (entités **sans décision courante**
> selon `load_bible` : une entité `human`/`inherited`/`namer`/`council`
> n'entre jamais, D-N8), même chaîne que N7 (namer v1 → revue ciblée →
> `invalidate_stale`), idempotent ; le périmètre voyage de bout en bout
> (`?scope=undecided` sur `rename-preview`, `params.scope` du job, CLI
> `rename-entities --scope identity|undecided`, refus explicite d'un
> périmètre inconnu). Bouton « re-trancher les replis identité » (écart (e)
> de N7 soldé) : aperçu GET puis job, reprise de conflits identique à la
> fiche œuvre (« arrêter et lancer » ; jobs CLI : arrêt coopératif sans
> relance). Écran Modèles : carte-guide `models.guide.namer.*` (qualités,
> réglage, note inter-familles relecteur/conseil + repli analyste) et badge
> « optionnel — repli sur analyste » au lieu de l'alerte
> (`RoleAssignmentOut.fallback`, namer → analyst). `stage.rename` labellisé
> (dialogues + historique complet de la fiche œuvre). Sujet d'aide
> `bible.naming` (trois niveaux, les trois actions, l'avertissement de
> propagation), clés `bible.naming.*`, `bible.undecided.*`,
> `bible.filter.decision.*` en/fr.
>
> Écarts assumés : (a) la ratification porte sur **toutes** les propositions
> namer courantes de l'œuvre — pas de sélection à la souris ; le dialogue
> affiche le compte, et la ratification unitaire reste possible par
> l'éditeur d'entité (D-N8) ; (b) les clés i18n du guide suivent la
> convention **livrée** par la migration LiteLLM
> (`models.guide.<role>.*` + `models.roles.optional_fallback`), la présente
> spec pré-datant la migration (`models.role.namer.*`) ; (c) l'indicateur
> des non décidées vit sous l'en-tête de page (tous onglets), pas dans le
> seul onglet entités ; (d) le filtre « keep » matche la stratégie courante
> contenant `keep` — les corrections du conseil n'ont pas de stratégie
> (elles remplacent la forme, elles ne la justifient pas) ; (e) l'aperçu
> `undecided` simule les v1 par des décisions **placeholder** (forme
> canonique, `id="sim:…"`, jamais persistées) — exact sur le rendu (« (non
> décidé) » disparaît, ref `v: 0 → 1`), borne haute pour les empreintes
> déjà périmées ; (f) l'aperçu d'impact de la ratification ne pré-bumpe pas
> la version au-delà du max des v+1 : seuls les chapitres mentionnant une
> entité ratifiée comptent (les formes ne changent pas).
>
> Preuves : `tests/unit/test_rename.py` (+7 — sélection non décidées,
> simulation placeholder v1 (version bible inchangée au-dessus du max,
> vierge 0 → 1), aperçu sans écriture, run v1 namer + correction du
> conseil + invalidation avec replis identités intacts, idempotence second
> run muet, périmètre inconnu refusé par le stage avant toute session) ;
> `tests/web/test_bible.py` (+4 — `?scope=undecided` avec périmètre
> `identity` intact et refus 400, propositions : aperçu → ratification
> v1→v2 human confiance `NULL`, invalidation, audit, e1 mécanique intact,
> re-jeu vide ; **verrou ancré sur l'aperçu** : versions prévisualisées
> seules ratifiées, proposition changée entre-temps écartée sans écriture ;
> **409 pendant un job de nommage actif**, job terminé ne bloque plus) ;
> `tests/orchestration/test_cli_jobs.py` (+1 — `--scope`
> inconnu refuse sans créer de job) ; `tests/web/test_llm_config.py`
> (fallback namer → analyst, autres `null`).
>
> **Durcissement post-revue** : la ratification est un verrou optimiste
> **ancré sur l'aperçu** — le client renvoie les versions prévisualisées
> (`expected_versions`, `GET /bible/proposals` → `POST /bible/proposals/apply`),
> une proposition apparue ou changée depuis (correction du conseil, autre
> édition) est écartée (`skipped`), jamais ratifiée à l'insu du relecteur ;
> une carte **vide** (`{}`) écarte tout (l'omettre, seul, retombe sur le
> verrou du snapshot courant, appel programmatique). Le serveur refuse en
> outre l'apply (409) tant qu'un job qui écrit des décisions namer est
> actif (pré-passe, re-nommage **ou pipeline** — le pipeline enchaîne la
> pré-passe —, `ACTIVE_STATUSES`) — le correcteur du conseil (`review.py`)
> n'est pas re-verrouillé par auteur : sa fenêtre de course est fermée par
> la sérialisation des jobs (la revue ne tourne que dans un job), pas par
> un verrou de ligne.
>
> Validation : 1231 tests
> verts, 1 ignoré (+12 ; l'état committé N7 comptait 1219 — le handover
> annonçait 1217, l'état réel du commit fait foi), mypy strict, ruff,
> build webui + `i18n:check` verts (905 chaînes, parité en/fr).

### N7 — Migration de l'existant (idempotente, append-only)

Commande CLI `factory rename-entities <work_id>` (+ bouton webui) :

1. Sélectionne les décisions `auteur="nomenclature"` de stratégie « identité »
   **dernière version**, jamais `human` ni `inherited`.
2. Les marque pour re-nommage : le `namer` écrit une **v+1** par entité
   (`auteur="namer"`), sans supprimer l'historique.
3. Relance la revue (N3) sur ces entités uniquement.
4. `invalidate_stale` (`audit/invalidation.py:245`) invalide les segments dépendants ;
   un `impact_preview` préalable (même mécanisme que `bible/edit.py:175`) affiche
   le nombre de segments/chapitres touchés **avant** toute écriture, avec
   confirmation.
5. Idempotent : une entité déjà v+1 `namer` est sautée.

> **Livré le 27/10 (tranche 6).** `src/factory/bible/rename.py` (sélection
> `identity_selection` sur la dernière version lue par `load_bible` — une
> décision `human`/`inherited`/`namer`/`council` plus récente exclut l'entité,
> D-N8 ; aperçu `rename_preview` sans écriture ; orchestration `run_rename`)
> + `src/factory/prepass/naming.py::rename_entities` (le namer sur périmètre
> fixé : mêmes lots, payload et validation mécanique que la pré-passe,
> persistance **v+1 append-only** ; l'en-tête « décisions déjà arrêtées »
> n'annonce que les formes hors périmètre — la justification identité n'est
> jamais présentée au namer, biais d'acquiescence D-N5) + job `rename`
> (`orchestration/stages.py`, conflits comme la pré-passe, `LLM_STAGES`) +
> CLI `factory rename-entities <work_id> [--yes] [--no-invalidate]` (aperçu
> borne haute puis confirmation avant le job) + webui
> `GET /api/works/{id}/bible/rename-preview` (lecteur, sans écriture).
> Revue ciblée : relecteur → conseil sur les nouvelles décisions seules,
> routage par risque N3 inchangé, corrections v+1 append-only ;
> `invalidate_stale` en fin de run sur la bible rechargée (invariant 6).
>
> Écarts assumés : (a) l'aperçu est une **borne haute** — les formes cibles
> sont inconnues avant le namer, la simulation retire les décisions du
> périmètre et pré-bumpe la version de bible (même mécanique que
> `edit._with_decision`) ; l'invalidation réelle, recalculée après écriture,
> reste exacte ; (b) `frequency` des entités reconstruites = alias le plus
> fréquent (proxy observable, n'ordonne que les lots, la fréquence par entité
> n'est pas persistée) ; (c) collisions et incohérences composées sont
> évaluées dans le périmètre relu — la couverture complète revient au
> prochain run de pré-passe ; (d) un crash entre namer et revue saute
> l'entité déjà re-tranchée au re-jeu (idempotence, point 5 ci-dessus) ;
> (e) le **bouton** webui arrive avec N6 (l'endpoint readonly, le job et le
> bilan `RenameResult` sont déjà en place ; aucune clé i18n n'existe encore).
> Pas de migration : rien de nouveau n'est persisté, les v+1 suivent le
> schéma existant.
>
> Preuves : `tests/unit/test_rename.py` (13 tests — sélection dernière
> version, aperçu borne haute sans écriture, v1+v2+v3 append-only avec
> correction du conseil, idempotence sans appel LLM, jamais re-tranché
> `human`/`namer`, collision laissant le repli re-sélectionnable, en-tête
> anti-acquiescence, dégradation sans `namer.md`, invalidation `stale`
> chapitre + traduction, `--no-invalidate`, étape LLM et verrous de job) ;
> `tests/web/test_bible.py::test_bible_rename_preview_endpoint` ;
> `tests/orchestration/test_cli_jobs.py::test_cli_rename_entities_refuses_unknown_work`.
> Validation : 1217 tests verts (+15), mypy strict, ruff.

### N8 — Documentation

- `docs/architecture.md` §6 : remplacer « Règles de nomenclature par défaut » par les
  trois niveaux (mécanique / éditorial / contrôle) et documenter `namer`.
- `docs/CHECKLIST.md` : cocher B5 résiduel une fois N3 livré ; nouvelle section
  « Nommage des entités » avec les jalons ci-dessous.
- `docs/rapport.md` : acter D-N1…D-N9 dans les décisions acquises.
- `AGENTS.md` : invariant 2 — préciser « une décision n'existe que si elle a été
  tranchée ; la conservation est un choix tracé » ; table des rôles.
- `docs/plan-migration-litellm.md` annexe 2 : carte-guide `namer`.

> **Livré le 27/10 (tranche 8, docs seules).** `architecture.md` §6 : le bloc
> « Règles de nomenclature par défaut » devient les **trois niveaux**
> (mécanique / éditorial / contrôle) documentant le `namer`, la règle
> « décision tranchée seulement », `keep` = choix tracé, la relecture à
> couverture complète + routage par risque et le job `rename` ; lignes
> `term_decisions` du modèle de données alignées (stratégie `keep`, confiance,
> auteurs `nomenclature`/`namer`/`council`/`human`/`inherited`).
> `docs/rapport.md` : **D-N1…D-N9 actés** dans les acquis (point 10) ;
> l'acquis 5 est réaligné sur la migration LiteLLM (D-M9 : le garde-fou
> inter-familles est porté par l'admin, `family_conflicts` n'existe plus).
> `AGENTS.md` : invariant 2 complété (« une décision n'existe que si elle a été
> tranchée ; la conservation est un choix tracé ») + **table des 10 rôles LLM**
> (replis, gardes inter-familles) ; statuts des plans rafraîchis
> (`V-1`…`V-7`+`V-11`). `plan-migration-litellm.md` annexe 2 : carte-guide
> `namer` alignée sur les clés livrées `models.guide.namer.*` (N6).
> `docs/CHECKLIST.md` §4bis : item N8/N9 coché, en-tête `N1`…`N8`.
> Aucun code ni test touché : compteur inchangé (1231 re-vérifié au rejeu).

### N9 — Version de prompts

`Settings.prompts_version` : `"v4"` → `"v5"` (`config.py:99-104`). Créer
`prompts/v5/` par copie de `prompts/v4/` + `namer.md` + mise à jour de
`review` (le prompt de relecture est dans le code : `_judge_system_prompt` reste
versionné par `prompt_version` dans la clé d'idempotence). Changer de version rejoue
les étapes concernées (invariant 6) : c'est la voie normale d'édition d'un prompt.
`tests/unit/test_prompt_formatting.py` : ajouter `namer`.

**Jalon partagé** : la bascule `v4` → `v5` est **unique** et commune avec
`docs/plan-qualite-pipeline.md` §6.1 (qui complète `prompts/v5/` avec `judge.md`,
`translate*.md`, `scene.md`, `repair.md`, `extract.*`). Si ce plan est livré en
premier, `prompts/v5/` existe déjà par copie de `v4` : n'y **ajouter** que `namer.md`
tant que `prompts_version` n'a pas basculé. Le numéro de migration `0020`
(`term_decisions.confidence`) est le premier de la série ; les suivants sont
réservés au plan qualité (tableau §6.1 de ce plan).

> **Livré avec N2 (27/10).** `prompts_version = "v5"` basculé ;
> `prompts/v5/` créé par copie de `v4/` + `namer.md` (les lots du plan qualité
> complètent ensuite `v5/` en place) ; `tests/unit/test_prompt_formatting.py`
> couvre `namer` (placeholders `__SOURCE_LANGUAGE__`/`__TARGET_LANGUAGE__`,
> mention « Langue de sortie ») ; changer de version rejoue les étapes
> concernées — voie normale d'édition d'un prompt (invariant 6).

## 5. Fichiers touchés

| Fichier | Changement |
|---|---|
| `src/factory/prepass/nomenclature.py` | `decide()` sans repli identité ; `NomenclatureProposal` ; `persist_decisions` filtre les `None` |
| `src/factory/prepass/naming.py` | **nouveau** : prompt, payload, `name_entities`, validation |
| `src/factory/prepass/composition.py` | **nouveau** : entités composées (pur) |
| `src/factory/prepass/review.py` | couverture complète, payload enrichi, critères, `needs_council`, résolution des collisions |
| `src/factory/prepass/pipeline.py` | rôle `namer` (repli `analyst`), chaînage N2→N3, manifeste |
| `src/factory/models/prepass.py` | `NamingDecision`, `NamingBatch`, `ReviewVerdict.confirm_keep` |
| `src/factory/models/bible.py` | `TermDecision.confidence`, commentaire `auteur` |
| `src/factory/db/orm.py` + migration `0020_*` | colonne `confidence` nullable |
| `src/factory/db/persist.py` | lecture/écriture de `confidence` |
| `src/factory/llm/config_store.py` | `"namer"` dans `KNOWN_ROLES` (optionnel) |
| `src/factory/config.py` | `prompts_version="v5"`, `naming_confidence_threshold`, `review_max_decisions` |
| `prompts/v5/*` | **nouveau** : copie v4 + `namer.md` |
| `src/factory/web/routers/bible.py` + `web/schemas.py` | exposition `confidence`/`strategie`, action de re-nommage |
| `src/factory/cli.py` | commande `rename-entities` |
| `webui/src/pages/…Bible…` (+ `api.ts`) | colonnes, filtres, actions en masse, indicateur « non décidé » |
| `locales/parts/*.en.json` | clés i18n |
| `docs/*` | cf. N8 |
| `tests/…` | cf. §6 |

## 6. Tests (priorités d'AGENTS.md)

**Unit (sans LLM)**
- `decide()` : profil `en`/`fr`/`other` → `target_form is None` ; `zh-s`/`ja` inchangés
  (non-régression des tests existants `test_nomenclature.py`, dont celui de la ligne 99
  qui asserte `strategie == "identité"` : **à réécrire** pour asserter l'absence de
  décision).
- `persist_decisions` : n'écrit rien pour une proposition sans `target_form` ;
  idempotent.
- `check_names` / assembleur : une entité non décidée n'est pas enforcée et s'affiche
  `(non décidé)` (tests existants renforcés).
- `name_entities` : lots ordonnés par fréquence, clé d'idempotence stable (mêmes IDs +
  mêmes versions → même clé ; changement de modèle/prompt → clé différente), entité
  absente de la réponse → non décidée, `human`/`inherited` jamais re-tranchés,
  collision intra-lot détectée.
- `needs_council` : table de vérité (désaccord, `keep` sur type commun, confiance <
  seuil, collision, incohérence d'entité composée — motif (v)) ; seuil lu depuis
  `Settings`.
- `composition` : `find_composites` / `check_composite_consistency` (frontières de
  mots, scripts sans espaces via `term_rules`, déterminisme, ordre stable).
- Prompts : `namer` formaté sans placeholder résiduel, pour plusieurs paires
  (`en→fr`, `ja→en`, `ru→fr`).
- Provenance : `auteur="namer"`, `strategie`, `confidence` persistés et relus par
  `load_bible`.

**Intégration (LLM simulé)**
- Pré-passe complète en→fr : zéro décision « identité » persistée ; les `keep` ont une
  justification ; v1 `namer` + v2 `council` selon le routage.
- Rejeu : relancer la pré-passe ne re-tranche ni `human` ni `inherited`.
- Migration `rename-entities` : aperçu d'impact exact, écriture append-only,
  `invalidate_stale` cohérent, idempotence.
- Webui (API) : filtre non décidé, tri par confiance, action en masse → invalidation.

**Évaluation (protocole d'AGENTS.md)**
- Jeu annoté humainement de noms propres par paire (personnages / lieux / factions /
  techniques / titres), notation MQM terminologie, avec **au moins une œuvre peu
  diffusée** comme témoin (piège de contamination).
- Ablation : (a) repli identité actuel, (b) mécanique seule, (c) + `namer`,
  (d) + conseil, sur le pilote de 20 chapitres ; métriques : taux de décisions
  éditorialement correctes, taux de `keep` justifiés, collisions résiduelles, coût.
- **Seuils fixés avant mesure** : `naming_confidence_threshold = 0.6` ;
  critère d'acceptation : **0 décision de repli non tranchée** persistée et
  ≥ 90 % des noms communs/toponymes descriptifs du jeu annoté traités (traduits ou
  `keep` justifié confirmé), seuils non révisables après mesure.

## 7. Ordre d'exécution et critères d'acceptation

1. N1 (plus de non-décision persistée) + tests unit → 2. N5 (colonne `confidence`,
   migration, modèles) → 3. N2 (`namer`, prompt v5, rôle optionnel) → 4. N3 (revue
   complète + routage + collisions) → 5. N4 (composition) → 6. N7 (migration/CLI) →
   7. N6 (webui) → 8. N8/N9 (docs, version de prompts) → 9. protocole d'évaluation.

   Avancement réel : N1 (27/10) → N2 (27/10) → N3 (27/10) → N5 (27/10, colonne
   `confidence` livrée après coup, la confiance ayant transité par la
   justification structurée entre N3 et la migration) → N4 (27/10,
   `prepass/composition.py`, motif (v) du routage, incohérences résiduelles
   au bilan) → N7 (27/10, `bible/rename.py` + `naming.rename_entities` v+1
   append-only, job `rename`, CLI `rename-entities`, endpoint
   `rename-preview`) → N6 (27/10, écran Bible : colonnes stratégie/confiance,
   filtres, indicateur non décidées, actions en masse — ratification des
   propositions + nommage des non décidées (`scope="undecided"`) + bouton
   replis identité ; écran Modèles : carte-guide namer + repli analyst
   affiché ; i18n en/fr) → N8/N9 (27/10, docs : `architecture.md` §6 en trois
   niveaux, `rapport.md` D-N1…D-N9, `AGENTS.md` invariant 2 + table des rôles,
   carte-guide `namer` annexe 2 ; bascule `prompts/v5` déjà faite avec N2) ;
   reste le protocole d'évaluation.

**Acceptation** : sur une œuvre en→fr (et ja→fr, ru→fr en non-régression), la pré-passe
ne persiste **aucune** décision « identité » de repli ; toute entité est soit décidée
(`namer`/`council`/`human`/`inherited`/règle déterministe, avec stratégie et
justification), soit explicitement non décidée et visible comme telle ; la revue couvre
toutes les décisions éligibles ; rerun sur la même œuvre = mêmes clés (idempotence,
aucune re-décision `human`/`inherited`). `mypy --strict`, `ruff`, suite complète
verts.

## 8. Risques et garde-fous

- **Coût** : revue complète + `namer` ajoutent des appels. Mitigations : lots
  (`NAMING_CHUNK`, `JUDGE_CHUNK`, `COUNCIL_CHUNK`), `review_max_decisions`
  configurable, `namer` en effort moyen et volume faible (une passe par œuvre),
  pilote de 20 chapitres pour extrapoler **avant** mise à l'échelle (AGENTS.md).
- **Qualité du `namer`** : une mauvaise décision se propage partout (AGENTS.md :
  « la pré-passe mérite le plus gros investissement de QA ») — d'où la revue complète,
  le routage par risque et l'aperçu d'impact avant toute migration.
- **Biais d'auto-préférence** : `namer`, `reviewer` et `council` doivent être de
  familles différentes ; garde-fou porté par l'admin (D-M9), rappelé dans la
  carte-guide, aucun code ne le vérifie.
- **Contamination** : les noms d'œuvres célèbres sont probablement mémorisés avec
  leurs traductions de fans ; le `namer` peut « se souvenir » d'une forme. Le jeu
  d'évaluation inclut une œuvre peu diffusée ; la justification obligatoire permet
  d'auditer.
- **Régression zh/ja** : leurs chemins déterministes sont **conservés** (pinyin,
  Hepburn, tables) ; le `namer` ne s'applique qu'aux entités sans décision
  déterministe. Tests de non-régression dédiés.
- **Invalidation massive** à la migration : `impact_preview` obligatoire avant
  écriture ; la commande est idempotente et reprenable.
- **Nombre de rôles** : `namer` optionnel avec repli `analyst` — aucune config
  existante n'est invalidée ; l'écran Modèles signale le repli actif.
- **Non-déterminisme du LLM** : température 0, clés d'idempotence sur IDs + versions,
  décisions persistées (la source de vérité est la base, pas la sortie du modèle) ;
  rejouer ne re-tranche pas ce qui est déjà écrit.
- **Biais de langue** : aucun mot-clé français/anglais dans les chemins par défaut ;
  les principes de nommage sont dans un prompt paramétré par les noms de langue du
  profil ; `languages.py` reste la seule source de règles **mécaniques** par profil.
