# Statut M1 — Pré-passe et bible

**Date** : 15/10/2026 · **Statut** : M1 complet — code, tests verts (99), mypy strict + ruff clean, smoke test LLM réel réussi

## Ce qui est fait

### Code (src/factory/)

- `llm/artifacts.py` — stockage content-addressed SHA-256 (provenance complète)
- `llm/budget.py` — plafond de budget par run, `BudgetExceeded`
- `llm/gateway.py` — client OpenAI-compatible : idempotence (clé sur IDs/versions), retry borné, fallback rôle, journalisation `llm_calls`, transport injectable (tests sans réseau)
- `llm/factory.py` — `build_gateway()` : wire depuis `Settings` + `models.yaml` + `.env` (`load_dotenv()`)
- `models/prepass.py` — schémas Pydantic : `ChapterExtraction`, `StyleGuideContent`, `ReviewResult`, `ReviewVerdict`, `CouncilDecision`, `TypeResolution`
- `prepass/map.py` — extraction structurée par chapitre (rôle extractor), parallélisé (session/chapitre), résumé → `summaries`
- `prepass/reduce.py` — résolution d'entités (regroupement exact + LLM analyst sur conflits de type), fréquences, 1re apparition, persistance idempotente
- `prepass/nomenclature.py` — décisions déterministes par type (pinyin, génériques lieux, suffixes factions/techniques, titres sémantiques), ordre fréquence décroissante, justification
- `prepass/style_guide.py` — guide de style (rôle analyst), append-only
- `prepass/review.py` — revue croisée (rôle judge, 2e famille), collisions, conseil (rôle council), corrections en nouvelles versions
- `prepass/pipeline.py` — orchestration map→reduce→nomenclature→style→review→gel, manifeste `runs`
- `db/persist.py` — ajout `load_work()` (reconstruit l'IR depuis la base)
- `db/orm.py` — `StyleGuide.content` → `Mapped[dict[str, Any]]`, `JsonType` → `JSONB().with_variant(JSON(), "sqlite")`
- `db/migrations/versions/0002_m1_bible.py` — 7 tables bible
- `cli.py` — commande `prepass <work_id> [--concurrency N]` fonctionnelle
- `models/ir.py` — ajout `chapter_hash()` (empreinte par chapitre, sur hashes de segments)

### Dépendances

- `pypinyin==0.55.0` ajouté (pyproject.toml + uv.lock)

### Tests (99 verts)

- `tests/unit/test_nomenclature.py` — 11 tests (pinyin, génériques, suffixes, ordre, justification)
- `tests/unit/test_reduce.py` — 6 tests (groupement, ambiguïté, idempotence persistance)
- `tests/unit/test_gateway.py` — 8 tests (idempotence, journalisation, fallback, budget, `json_mode` on/off)
- `tests/unit/test_factory.py` — 3 tests (surcharge modèle dev/test `OPENAI_MODEL`, `json_mode` désactivé, rôles conservés sans dev/test)
- `tests/unit/test_artifacts.py` — 3 tests
- `tests/unit/test_budget.py` — 4 tests
- `tests/unit/test_review.py` — 3 tests (détection collisions)
- `tests/integration/test_prepass_pipeline.py` — 2 tests (pipeline complet + idempotence, stub LLM)
- `tests/helpers.py` — `build_stub_gateway` (+ param `json_mode`), `make_transport`, `never_called`, `default_models`
- `tests/conftest.py` — `StaticPool` (sessions partagées en mémoire)
- `tests/__init__.py`, `tests/unit/__init__.py`, `tests/integration/__init__.py`

### Validation

- 99 tests verts
- mypy strict clean (38 fichiers)
- ruff clean
- alembic heads : 0001 → 0002 (head)
- CLI : `ingest` + `prepass` câblés
- Smoke test LLM réel réussi (2 chapitres, `unsloth/qwen3.8-27b`)

## Smoke test LLM réel : réussi (15/10)

Le backend `https://ai.charbonnier.com/v1` est de nouveau disponible (cooldown terminé).
Le modèle du `.env` est `unsloth/qwen3.8-27b` (c'est le **seul** modèle à utiliser en dev/test).

**Résultat** : `bible v1 gelée : 8 entités, 14 décisions, 0 collisions résiduelles`
Pipeline complet map→reduce→nomenclature→style→review→gel, 10 appels LLM (extractor×2, analyst×1, judge×1, council×6), tous `ok`, tous sur `unsloth/qwen3.8-27b`. Le council a corrigé les décisions déterministes de la nomenclature (ex. `他` « Ta »→« Il », `城门` « Chengmen »→« Portes de la ville », `任务一` « Renwuyi »→« Mission 1 »).

**Deux correctifs nécessaires pour que le modèle du `.env` fonctionne :**

1. **Surcharge du modèle dev/test** (`llm/factory.py`) : le modèle par rôle venait de `models.yaml` (rôles `anthropic/claude-*` / `openai/gpt-5`, indisponibles sur ce backend). `build_gateway()` surcharge désormais **tous les rôles** avec `OPENAI_MODEL` (fichier `.env`) quand elle est définie — appliqué **après** `load_models`, qui impose la contrainte `judge ≠ translator` (invariant 5) sur la config versionnée. En dev/test on valide le pipeline, pas la qualité : un seul modèle pour tous les rôles est acceptable.
2. **Mode JSON désactivé pour le modèle dev/test** (`llm/gateway.py`) : `unsloth/qwen3.8-27b` est un modèle de raisonnement qui, en `response_format: json_object`, place le JSON dans le champ `reasoning` et laisse `content` **vide** → la passerelle levait « réponse vide ». Ajout d'un drapeau `json_mode` (défaut `True`) ; `build_gateway` le passe à `False` pour le modèle dev/test. Sans ce mode, le JSON sort bien dans `content` (le prompt impose déjà le JSON strict).

**Commande de re-run** (les fichiers smoke sont jetables, gitignores `smoke.*`) :
```powershell
$env:PYTHONIOENCODING="utf-8"
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
$env:FACTORY_DB_URL="sqlite+aiosqlite:///<local-repo>/smoke.db"
uv run --no-sync translate-factory prepass wsmoke --concurrency 2
```
`smoke_work.txt` (2 chapitres, sans BOM) et `smoke.db` (ingesté) sont en place.

## À faire avant de clôturer M1

- [x] Smoke test LLM réel — réussi (voir section ci-dessus)
- [x] `load_dotenv()` idempotent — `override=False` explicite dans `build_gateway` (ne surcharge jamais les vars existantes, ex. `FACTORY_DB_URL`)
- [x] `docs/CHECKLIST.md` mis à jour (cases M1 cochées + note de validation)
- [x] `artifacts/` nettoyé (10 payloads jetables supprimés) ; `smoke_work.txt`/`smoke.db` conservés (jetables, gitignores) pour re-run
- [x] `.gitignore` couvre `artifacts/` et `smoke.*`

## Notes techniques

- **BOM UTF-8** : PowerShell `Set-Content -Encoding UTF8` et l'outil `write` ajoutent un BOM sur cet environnement Windows. Le parser ne reconnaît pas `第N章` avec BOM. Utiliser `[System.IO.File]::WriteAllText` avec `UTF8Encoding($false)` pour les fichiers de test.
- **Venv** : le venv initial était un venv Linux (WSL) corrompu sous Windows (`lib64` reparse point). Supprimé et recréé avec `uv sync`.
- **JsonType** : `JSONB().with_variant(JSON(), "sqlite")` — le variant `Text()` ne sérialisait pas les dicts sur SQLite.
- **Concurrence map** : une session par chapitre (SQLite fichier pour les tests, pas `:memory:` + StaticPool en concurrence).
- **`register` → `register_info`** : le champ `register` de `ChapterExtraction` shadowait un attribut de `BaseModel` ; renommé avec `alias="register"` pour préserver la compatibilité JSON.
- **Modèle de raisonnement + `json_object`** : `unsloth/qwen3.8-27b` (backend dev/test) place le JSON dans le champ `reasoning` et laisse `content` vide quand `response_format: json_object` est envoyé. Sans ce mode, le JSON sort dans `content`. D'où le drapeau `json_mode` de la passerelle (désactivé pour le modèle dev/test). À re-vérifier si un autre modèle est branché en dev/test.
