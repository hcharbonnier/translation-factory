# Statut M2 — Traduction, QA et métriques

**Date** : 15/10/2026 · **Statut** : M2 code terminé — 159 tests verts, mypy strict clean,
ruff clean, `docs/CHECKLIST.md` mis à jour. Les items §3 (mypy, override `ahocorasick`, ruff,
CHECKLIST) sont **faits**. Restent : le run à l'échelle 100 chapitres (hors périmètre, dépend
d'une œuvre réelle) et le smoke test LLM réel (optionnel, §3.6).

> **Objectif de ce fichier** : permettre à un agent au contexte vierge de reprendre la tâche
> sans re-découvrir l'état. Lire aussi `AGENTS.md` (invariants), `docs/CHECKLIST.md` (cases M2),
> `docs/implementation-plan.md` §6.3–6.4 (détail M2), et `STATUS_M1.md` (conventions du projet).

## 1. Ce qui est FAIT (code, src/factory/)

Tous les modules M2 sont écrits et importent proprement. Tests : **159 verts**
(99 existants M0/M1 + 60 nouveaux M2).

### Migration
- `db/migrations/versions/0003_m2_translation.py` — crée `segment_terms`, `translations`,
  `qa_results`, `llm_calls`, `runs` (les ORM existaient déjà dans `db/orm.py` mais n'avaient
  **aucune migration** ; les tests passaient car `Base.metadata.create_all` crée tout, mais
  PostgreSQL/Alembic les aurait manquées). Head = 0003.

### Modèles (Pydantic)
- `models/translation.py` — `Speaker`, `SceneReference`, `SceneAnalysis` (champ `register_info`
  avec `alias="register"` + `ConfigDict(populate_by_name=True)` — **même piège que M1** : `register`
  shadowait un attribut de `BaseModel`), `TranslationItem`, `TranslationOutput`.
- `models/bible.py` — **corrigé** : `StyleGuide.content` est `dict[str, Any]` (était `dict[str, str]`,
  mais `register_by_scene` est un dict imbriqué → ValidationError en `load_bible`).

### Contexte (invariant 3 : déterministe)
- `context/alias_index.py` — `AliasIndex` (Aho-Corasick via `pyahocorasick`, import `ahocorasick`).
  `detect`, `entities_in`, `counts_by_entity`, `iter_matches`. **Garde `_built`** : un automaton vide
  (aucun `add_word`) ne supporte pas `.iter()` → retourne `[]`.
- `context/assembler.py` — `Window`, `Continuity`, `AssembledContext`, `assemble_context()`.
  5 blocs : (1) préfixe stable (guide de style + noyau bible top-N par fréquence), (2) arc,
  (3) entités présentes (décisions + **fiches à date** `revealed_at_chapter <= chap` + matrice
  d'appel à date), (4) continuité (résumé chap. préc. + dernières lignes traduites), (5) fenêtre.
  `context_hash` = sha256 sur **IDs/versions seulement** (invariant 1) : hashes de segments,
  `(entity_id, decision_version)`, `(entity_a, entity_b, version)`, résumé préc. `(ref, version)`,
  dernières lignes `(segment_id, sha256(texte))`, `bible_version`, `prompt_version`, `translator_model`.

### Passerelle LLM
- `llm/adapter.py` — **nouveau** : `normalize_message` (préfère `content`, retombe sur
  `reasoning`/`reasoning_content` pour les modèles de raisonnement), `extract_json` (1er objet JSON
  équilibré, tolère du texte de raisonnement autour), `NoJsonError`. **Branché dans `llm/gateway.py`** :
  `_call_model` utilise `normalize_message`, `_parse` utilise `extract_json` (et lève si le JSON n'est
  pas un dict). Import `json` retiré de gateway (remplacé par `extract_json`).
- `llm/budget.py` — **ajouté** `status()` → `ok` (<90 %) / `pause` (90–100 %) / `stop` (>=100 %).
  Les signaux Temporal restent en M3.

### Traduction
- `translation/scene.py` — `analyze_scene` (rôle `analyst`, prompt `scene.md`), `scene_to_text`,
  `scene_key` (idempotence sur `context_hash` + modèle analyste).
- `translation/translator.py` — `translate_window` (rôle `translator`, prompt `translate.md`,
  `TRANSLATE_TEMPERATURE=0.2`, sortie `TranslationOutput` → `{id: fr}`), `translation_key` (appel LLM,
  par fenêtre) et `translation_row_key` (**par segment**, UNIQUE en base).
- `translation/repair.py` — `repair_window` (rôle `translator`, prompt `repair.md`, segments fautifs
  uniquement), `MAX_REPAIR_ATTEMPTS=2`, `repair_key` + `repair_row_key` (par segment).
- `translation/pipeline.py` — `run_translation` + `_translate_chapter` : par chapitre (fenêtre =
  chapitre, séquentiel pour la continuité) : assemblage → scène → traduction → boucle QA (déterministe
  + juge) → réparation (max 2) → finalisation (statut `accepted`/`flagged`, persistance traductions +
  `qa_results`). **Idempotent** : `_is_finalized` saute un chapitre déjà finalisé avec le même
  `context_hash`. `_persist_translation` upsert par `idempotency_key`.

### QA (invariant 5)
- `qa/deterministic.py` — 9 contrôles purs : `alignment`, `inline_tags`, `cjk_residual`, `ratio`
  (bornes par type, **assouplies** : narration/dialogue/system [0.4–0.5, 4.0], poem [0.3, 5.0]),
  `numbers`, `names` (terme de bible présent dans le source doit être dans la traduction), `loops`,
  `dialogue_punctuation`, `tu_vous` (heuristique). `run_deterministic_checks`.
- `qa/judge.py` — `judge_window` (rôle `judge`, prompt `judge.md`, `JudgeResult`), `judge_key`
  (sur `context_hash` + empreinte de la traduction + modèle juge).
- `qa/routing.py` — `route` (échec déterministe → `repair` ; critique/major juge → `repair` ;
  confiance <0.6 ou >3 minor → `flagged` ; sinon `accepted`), `score` (confiance pénalisée par
  gravité). Seuils : `CONFIDENCE_THRESHOLD=0.6`, `MINOR_ISSUE_THRESHOLD=3`.

### Évaluation + CLI
- `evaluation/bench.py` — `run_bench` : bloc contigu de `sample_size` chapitres (continuité),
  mesure coût/tokens/durée via `llm_calls` (run_id), **extrapole** à l'œuvre entière (échelle linéaire).
  `BenchResult.summary()`.
- `cli.py` — commandes `translate <work_id>` et `bench <work_id> [--sample-size N] [--start N]` câblées
  (run_id `translate-{work_id}` / `bench-{work_id}`).

### Persistance
- `db/persist.py` — **ajouté** `load_bible(session, work_id) -> Bible | None` : dernière décision par
  entité, dernier guide de style, derniers résumés par (scope, ref_id), tous les faits et règles
  d'appel. `bible_version` = max(version des décisions, version du guide).

## 2. Tests (tests/)

**159 verts.** Nouveaux fichiers M2 :
- `unit/test_alias_index.py` (7) — détection, positions, entités, comptes, index vide, pas de faux
  positif (sous-chaîne d'un alias plus long).
- `unit/test_assembler.py` (9) — 5 blocs, entités présentes, `context_hash` déterministe / change avec
  fenêtre / version bible / continuité, **fiches à date** (filtrage `revealed_at_chapter`), préfixe
  stable indépendant de la fenêtre.
- `unit/test_deterministic.py` (17) — chaque contrôle (pass/fail).
- `unit/test_routing.py` (11) — accepted/flagged/repair, score.
- `unit/test_adapter.py` (9) — `normalize_message` (content/raisonnement/vide), `extract_json`
  (direct, raisonnement autour, imbriqué, guillemets échappés, absent).
- `unit/test_scene.py` (4) — messages, `scene_to_text`, parsing, idempotence.
- `integration/test_translation_pipeline.py` (2) — **pipeline complet** ingest→pré-passe→traduction
  (LLM stub), traductions persistées + terme de bible respecté + QA enregistrée ; idempotence
  (re-run sans doublon). **Base SQLite fichier** (le map parallèle du pré-passe ouvre une session par
  chapitre — pas `:memory:` + StaticPool en concurrence).

Le stub LLM de l'intégration dispatche sur le contenu du prompt système :
`extracteur`/`guide de style`/`relecteur`/`conseil`/`entité ambiguë` (pré-passe) et
`prépare la traduction`/`correcteur bilingue`/`Réparation ciblée`/`traducteur littéraire` (M2).
**Piège évité** : les traductions stub doivent avoir un ratio fr/zh dans les bornes, sinon le contrôle
`ratio` échoue → boucle de réparation → flaggé. Utiliser des traductions courtes ("Lin Daiyu.", "Il vint.").

## 3. À FAIRE (dans l'ordre)

1. **Corriger les 27 erreurs mypy strict** (liste exacte §4).
2. **Ajouter `ahocorasick` aux overrides mypy** dans `pyproject.toml`
   (`[[tool.mypy.overrides]]` `ignore_missing_imports`, comme `ebooklib`/`opencc`).
3. **Exécuter ruff** : `uv run --no-sync ruff check src tests` et corriger (imports non triés, etc.).
4. **Re-exécuter** : `uv run --no-sync pytest -q` (doit rester 159 verts), `uv run --no-sync mypy`
   (doit être clean), `uv run --no-sync ruff check src tests` (clean).
5. **Mettre à jour `docs/CHECKLIST.md`** : cocher les cases M2 faites (migrations 0003, alias_index,
   assembler, context_hash, scene, translator, gateway+adapter, budget, deterministic, judge, routing,
   repair, journalisation llm_calls, banc d'essai). Laisser non-cochées : le run à l'échelle 100
   chapitres (dépend d'une œuvre réelle de 100 ch. — **hors périmètre**, comme la note M1).
6. **Optionnel (comme M1)** : smoke test LLM réel sur 2 chapitres avec `unsloth/qwen3.8-27b`
   (modèle du `.env`) via `uv run --no-sync translate-factory translate wsmoke` — à faire seulement si
   le backend est disponible ; sinon documenter comme M1.

## 4. Erreurs mypy strict EXACTES (27, 4 fichiers) — et leur correction

**`src/factory/context/alias_index.py:13`** — `Cannot find implementation or library stub for module
named "ahocorasick"`. → ajouter à `pyproject.toml` :
```toml
[[tool.mypy.overrides]]
module = ["ahocorasick", "ahocorasick.*"]
ignore_missing_imports = true
```

**`src/factory/db/persist.py:175`** — `Incompatible types in assignment (expression has type
"Summary | None", variable has type "TermDecision | None")`. Dans `load_bible`, la variable `cur` est
réutilisée dans deux boucles (décisions puis résumés). → renommer la 2e en `cur_summary` (ou une
variable distincte par boucle).

**`src/factory/context/assembler.py`** (24 erreurs) — annotations `object` trop larges. J'ai **déjà
ajouté l'import** `from factory.models.bible import AddressRule, Bible, Entity, TermDecision`.
Il reste à remplacer les annotations `object` par les vrais types :
- `_entity_by_id(bible) -> dict[str, object]` → `dict[str, Entity]`
- `_decision_by_entity(bible) -> dict[str, object]` → `dict[str, TermDecision]`
- `_core_decisions(bible, limit) -> list[object]` → `list[TermDecision]` (l'erreur :92 vient de là)
- `_address_rules_a_date(bible, present, chapter_index) -> list[object]` → `list[AddressRule]`
- `_context_hash(...)` : paramètres `decisions: dict[str, object]` → `dict[str, TermDecision]`,
  `address_rules: list[object]` → `list[AddressRule]`.
- Dans `_block_entities`/`_block_arc`/`_block_continuity`/`_block_prefix` : les `.get()` sur les dicts
  retournent `Entity | None` / `TermDecision | None` (plus `object`), ce qui résout les erreurs
  `attr-defined` (lignes 113, 129–132, 156–159, 170–174, 214, 220).

**`src/factory/translation/pipeline.py`** (2 erreurs) :
- Ligne 80 (`_arc_for`) : `"object" has no attribute "index"`. La fonction `_arc_for(work, chapter_index)`
  retourne `object | None` → changer la signature en `-> Arc | None` (importer `Arc` depuis
  `factory.models.ir`).
- Ligne 255 : `Argument "arc" to "assemble_context" has incompatible type "object"` — résolu une fois
  `_arc_for` retournant `Arc | None`.

## 5. Décisions techniques clés (à respecter)

- **Invariant 1** : `context_hash` et clés d'idempotence **jamais sur du texte brut** — uniquement
  IDs, versions et `sha256` de texte. Vérifier toute nouvelle clé.
- **Invariant 2** : les termes de bible sont obligatoires (contrôle `names` + prompt).
- **Invariant 3** : détection d'entités par **Aho-Corasick** sur la table d'alias (pas de vecteur).
  Fiches à date (`revealed_at_chapter <= chapitre courant`).
- **Invariant 5** : QA en 2 étages (déterministe puis juge, famille ≠ traducteur). Le `flagged`
  n'implique **aucun humain** (donnée de comparaison).
- **Invariant 6** : idempotence — clé consultée avant tout appel LLM ; chapitre finalisé avec le même
  `context_hash` est sauté.
- **Clés par segment** : `translations.idempotency_key` est UNIQUE → une clé **par segment**
  (`translation_row_key` / `repair_row_key`), distincte de la clé d'appel LLM (par fenêtre).
- **Modèle dev/test** : `build_gateway` surcharge tous les rôles avec `OPENAI_MODEL` (`.env`) et
  désactive `json_mode` (modèle de raisonnement). Ne pas casser ce comportement (M1).

## 6. Commandes

```powershell
# Depuis <local-repo>
$env:PYTHONIOENCODING="utf-8"
uv run --no-sync pytest -q                 # 159 tests
uv run --no-sync mypy                      # doit être clean (27 erreurs actuelles)
uv run --no-sync ruff check src tests      # à exécuter
uv run --no-sync alembic heads             # head = 0003
```

- Pas de dépôt git ici (`git status` → "not a git repository") : travailler directement sur les fichiers.
- `.env` (hors dépôt) : `OPENAI_APIKEY`, `OPENAI_URL`, `OPENAI_MODEL=unsloth/qwen3.8-27b`.
- `smoke_work.txt` / `smoke.db` (M1, gitignores `smoke.*`) existent pour un éventuel smoke test.

## 7. Points de vigilance / pièges déjà rencontrés

- `register` shadowe un attribut `BaseModel` → toujours `alias` + `populate_by_name` (M1 + M2).
- Aho-Corasick vide ne supporte pas `.iter()` → garde `_built`.
- F-strings : pas de `'` dans une chaîne `'...'` (ex. `d'arc`, `l'œuvre`) → SyntaxError.
- Ratio fr/zh : le français est plus verbeux ; segments courts → ratio élevé. Bornes assouplies.
- `StyleGuide.content` doit être `dict[str, Any]` (contenu imbriqué `register_by_scene`).
- Intégration : base SQLite **fichier** (pas mémoire) pour le map parallèle du pré-passe.
