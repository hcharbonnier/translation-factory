# Statut M3 — Orchestration Temporal, idempotence, reprise

**Date** : 15/10/2026 · **Statut** : **code M3 écrit et vert** (mypy strict clean, ruff clean,
159 tests existants toujours verts). **Reste à faire : écrire les tests d'intégration M3
(`tests/integration/test_book_workflow.py`), les exécuter, puis cocher `docs/CHECKLIST.md` §M3.**

> **Objectif de ce fichier** : permettre à un agent au contexte vierge de reprendre la tâche sans
> re-découvrir l'état. Lire aussi `AGENTS.md` (invariants), `docs/CHECKLIST.md` (cases M3),
> `docs/implementation-plan.md` §5 (workflows Temporal), et `STATUS_M2.md` (conventions + stub LLM).

## 0. Résumé de l'état (à vérifier en premier)

```powershell
# Depuis <local-repo>
$env:PYTHONIOENCODING="utf-8"
uv run --no-sync pytest -q            # doit faire 159 verts (les tests M3 ne sont PAS écrits)
uv run --no-sync mypy                 # doit être clean
uv run --no-sync ruff check src tests # doit être clean
```

Le code M3 est **complet et importable**. Seuls les **tests d'intégration** et la **CHECKLIST**
manquent. Ne pas réécrire le code M3 — l'ajouter aux tests.

## 1. Ce qui est FAIT (code, src/factory/)

### Pipeline (réutilisation)
- `translation/pipeline.py` — **ajouté** `translate_chapter(session, work_id, chapter_index, *,
  gateway, settings, models) -> ChapterResult` : unité d'activité M3. Charge l'œuvre + la bible par
  appel (activité sans état), construit l'`AliasIndex`, charge les 4 prompts, appelle `_translate_chapter`
  (existant, M2). **Idempotent** : `_is_finalized` saute un chapitre déjà finalisé avec le même
  `context_hash`. **Ne commit pas** (le scope de session de l'activité commit). `run_translation` (M2)
  est inchangé (toujours utilisé par la CLI directe et les tests M2).

### Conteneur de dépendances
- `temporal/deps.py` — `Deps` (dataclass : `settings`, `models`, `sessions`, `gateway_factory`),
  `init_deps(deps)`, `get_deps()` (lève `RuntimeError` si non initialisées). Singleton module-level.
  `GatewayFactory = Callable[[str], LlmGateway]` (run_id → passerelle). Les activités appellent
  `get_deps()` à l'exécution (pas au import).

### Activités (`temporal/activities/translation.py`)
- Constantes module-level (évaluées à l'import, hors sandbox) : `ACTIVITY_TIMEOUT = timedelta(minutes=5)`,
  `RETRY_POLICY = RetryPolicy(maximum_attempts=3, initial_interval=1s, backoff_coefficient=2.0,
  maximum_interval=30s)`, `FINAL_STATUSES = ("accepted", "flagged")`.
- `@activity.defn translate_chapter_activity(work_id, chapter_index) -> ChapterResult` : ouvre un
  `session_scope(deps.sessions)`, `gateway = deps.gateway_factory(f"translate-{work_id}")`, appelle
  `translate_chapter(...)`.
- `@activity.defn budget_status_activity(work_id) -> str` : `Budget(deps.settings.budget_usd,
  run_id=f"translate-{work_id}").status(session)` → `ok`/`pause`/`stop`.
- `@dataclass BookSummary` (`work_id`, `total_segments`, `total_accepted`, `total_flagged`,
  `total_repairs`).
- `@activity.defn summarize_activity(work_id) -> BookSummary` : compte en base les traductions finales
  de l'œuvre (joins `translations`→`segments`→`chapters` où `work_id`). `total_repairs` = nb segments
  distincts avec une traduction finale `attempt > 1`.

### Workflows
- `temporal/chapter_workflow.py` — `@workflow.defn class ChapterWorkflow` : `run(work_id, chapter_index)
  -> ChapterResult` = `workflow.execute_activity(translate_chapter_activity, args=[...],
  start_to_close_timeout=ACTIVITY_TIMEOUT, retry_policy=RETRY_POLICY)`.
- `temporal/arc_workflow.py` — `@workflow.defn class ArcWorkflow` : `run(work_id, arc_index,
  chapter_indices: list[int]) -> list[ChapterResult]`. **Chapitres séquentiels** (continuité) ; chaque
  chapitre = `workflow.execute_child_workflow(ChapterWorkflow.run, args=[work_id, chapter_index],
  id=f"{work_id}.a{arc_index:02d}.c{chapter_index:04d}")`.
- `temporal/book_workflow.py` — `@workflow.defn class BookWorkflow` :
  - `@dataclass ArcInfo` (`arc_id: str`, `arc_index: int`, `chapter_indices: list[int]`) — serialisable.
  - `class BudgetStopped(Exception)`.
  - Signaux : `pause` (`_paused=True`), `resume` (`_paused=False`), `stop` (`_stopped=True`).
  - Query `state() -> dict` : `{"paused", "stopped", "at_gate"}`.
  - `_wait_resume()` : `_paused=True`, `_at_gate=True`,
    `await workflow.wait_condition(lambda: (not self._paused) or self._stopped)`, `_at_gate=False`,
    puis `raise BudgetStopped` si `_stopped`.
  - `run(work_id, arcs: list[ArcInfo], arc_concurrency: int, gate: bool) -> BookSummary` :
    - Boucle par lots de `arc_concurrency` arcs.
    - Lot = `workflow.execute_child_workflow(ArcWorkflow.run, args=[work_id, arc.arc_index,
      arc.chapter_indices], id=arc.arc_id)` ; `completed = await workflow.wait(cast("list[Any]",
      handles), return_when="ALL_COMPLETED")` puis `handle.result()` sur chaque (propage les échecs).
    - **Après chaque lot SAUF le dernier** : si `gate` → `_wait_resume()` ; `status =
      budget_status_activity` ; si `_stopped` ou `status=="stop"` → `raise BudgetStopped` ; si
      `status=="pause"` → `_wait_resume()` ; puis `workflow.continue_as_new(args=(work_id,
      arcs[offset:], arc_concurrency, gate))`.
    - **Après le dernier lot** : `return await workflow.execute_activity(summarize_activity, ...)`.

### Worker + CLI
- `temporal/app.py` — `TASK_QUEUE = "translation-factory"`, `WORKFLOWS = [BookWorkflow, ArcWorkflow,
  ChapterWorkflow]`, `ACTIVITIES: list[Callable[..., Any]] = [translate_chapter_activity,
  budget_status_activity, summarize_activity]`. `build_worker(client, settings)` (init `deps` +
  `Worker(...)`). `run_worker()` (`ensure_schema` + `Client.connect(settings.temporal_address)` +
  `worker.run()` + `engine.dispose()`).
- `cli.py` — commande `worker` → `asyncio.run(run_worker())`. Commande `translate <work_id>
  [--temporal]` : par défaut = chemin direct M2 (inchangé) ; `--temporal` → `_translate_temporal`
  (charge l'œuvre, construit la liste `ArcInfo` depuis `work.arcs`/`work.chapters`, `Client.connect`,
  `client.start_workflow(BookWorkflow.run, args=[work_id, arcs, settings.arc_concurrency, False],
  id=f"book-{work_id}", task_queue=TASK_QUEUE)`, `await handle.result()`, affiche le résumé).
- `tests/helpers.py` — `build_stub_gateway(session, ...)` : param `session` rendu **optionnel**
  (`AsyncSession | None`, `del session` — la passerelle reçoit la session par appel, pas au
  constructeur). Les tests M2 passent toujours une session (compatible).

## 2. À FAIRE (dans l'ordre)

1. **Écrire `tests/integration/test_book_workflow.py`** (détail §3). C'est le seul vrai travail restant.
2. **Exécuter** : `uv run --no-sync pytest -q` (159 + les nouveaux M3), `uv run --no-sync mypy`
   (clean), `uv run --no-sync ruff check src tests` (clean).
3. **Mettre à jour `docs/CHECKLIST.md` §M3** : cocher les cases faites (book/arc/chapter workflows,
   activités idempotentes, retries+timeouts, reprise après crash, budget branché sur signaux, critère
   « test de coupure en plein run sans doublon »). Ajouter une note de validation (nb tests, mypy/ruff).
   Le « run 100 chapitres » reste hors périmètre (dépend d'une œuvre réelle) — comme M1/M2.

## 3. Détail des tests à écrire (`tests/integration/test_book_workflow.py`)

### Infrastructure de test (fixture)
- **Base SQLite FICHIER** (pas `:memory:`) : `create_async_engine(f"sqlite+aiosqlite:///{tmp_path/'test.db'}",
  connect_args={"timeout": 30})` + `Base.metadata.create_all` + `async_sessionmaker(engine,
  expire_on_commit=False)`. Les activités ouvrent des sessions concurrentes → fichier requis (comme M2).
- **Œuvre de test** : 4 chapitres, 2 segments chacun, `林黛玉` dans plusieurs (pour exercer le terme de
  bible). Exemple :
  ```
  第一章 醒来
  他睁开眼睛。
  "你醒了。"林黛玉说。
  第二章 入城
  他来到洛阳城。
  林黛玉在等他。
  第三章 修炼
  林黛玉开始修炼。
  第四章 出关
  他离开了洛阳城。
  ```
- **Setup** (hors Temporal) : `pipeline.ingest_file(session, path, work_id="w1")` puis
  `prepass_pipeline.run_prepass(session, sessions, work, gateway, settings(), default_models(),
  concurrency=2)` avec un stub gateway (transport = handler M2, §5). Commit.
- **Deps** : `deps_mod.init_deps(Deps(settings=settings(), models=default_models(), sessions=sessions,
  gateway_factory=lambda run_id: build_stub_gateway(None, make_counting_transport(handler, counter),
  tmp_path/"art", run_id=run_id)))`. **À définir AVANT de démarrer le worker.**
- **Settings** : `Settings(prompts_dir=REPO_ROOT/"prompts", artifacts_dir=tmp_path/"art")`
  (`REPO_ROOT = Path(__file__).resolve().parents[2]`).
- **Environnement Temporal** : `WorkflowEnvironment.start_time_skipping()` pour completes /
  continue-as-new / idempotence / budget-stop ; **`WorkflowEnvironment.start_local()` UNIQUEMENT pour le
  test de crash** (reprise après mort du worker — voir §4, le time-skipping ne réassigne pas un worker
  mort). `client = env.client`.
- **Worker** : `Worker(client, task_queue="tq", workflows=WORKFLOWS, activities=ACTIVITIES)` (importer
  de `factory.temporal.app`). Démarrer : `wt = asyncio.create_task(worker.run())`.
- **Compteur d'appels LLM** : `counter = {"n": 0}` ; `make_counting_transport(handler, counter)` =
  transport async qui incrémente `counter["n"]` puis appelle `handler(model, body)` (voir `make_transport`
  dans `tests/helpers.py` comme modèle).

### Les 5 tests
1. **`test_book_workflow_completes`** (time-skipping) : 4 `ArcInfo` (1 chapitre chacun, `arc_id=
   f"w1.a{i:02d}"`, `arc_index=i`, `chapter_indices=[i+1]`), `arc_concurrency=4`, `gate=False`.
   `client.start_workflow(BookWorkflow.run, args=[...], id="book-w1", task_queue="tq")`.
   `result = await handle.result()`. Assert : `result.total_segments == 8`,
   `result.total_accepted + result.total_flagged == 8`, `counter["n"] == 12` (3 appels/chapitre :
   scène+traduction+juge, pas de réparation car le juge stub ne renvoie pas d'issues).
2. **`test_continue_as_new`** (time-skipping) : 4 `ArcInfo`, `arc_concurrency=2`, `gate=False` →
   2 lots → **1 continue-as-new**. `result = await handle.result()` (le client suit la chaîne
   continue-as-new automatiquement). Assert : `result.total_segments == 8`, `counter["n"] == 12`.
   (Optionnel : vérifier via `handle.description()` ou l'historique qu'il y a eu continue-as-new, mais
   le résultat correct suffit.)
3. **`test_worker_crash_recovery_no_duplicates`** (**start_local()**) : 2 `ArcInfo` (chapitres 1, 2),
   `arc_concurrency=1`, `gate=True`. Séquence (VALIDÉE en spike, §4) :
   - Démarrer le workflow ; poller `await handle.query("state")` jusqu'à `at_gate == True`
     (batch 1 = chapitre 1 terminé, workflow en attente de `resume`).
   - **Crash** : `wt.cancel(); await wt` (worker 1 mort).
   - **Reprise** : créer worker 2 (`wt2 = asyncio.create_task(worker2.run())`), `await asyncio.sleep(1.0)`.
   - `await handle.signal("resume")`.
   - `result = await asyncio.wait_for(handle.result(), timeout=60)`.
   - Assert : `result.total_segments == 4`, `counter["n"] == 6` (3/chapitre × 2 ; **pas 9** — le
     chapitre 1 n'est PAS re-exécuté). Vérifier aussi en base : `len(Translation finale) == 4`.
4. **`test_activity_idempotent_on_retry`** (time-skipping) : 1 `ArcInfo` (chapitre 1),
   `arc_concurrency=1`, `gate=False`. **Activité flaky** : `@activity.defn(name="translate_chapter_activity")
   async def flaky(work_id, chapter_index)` qui fait le vrai travail (`session_scope` +
   `translate_chapter(...)` = LLM calls + commit) puis, si un drapeau module-level `flaky_state["failed"]`
   est False, le passe à True et `raise RuntimeError("crash simulé après commit")` ; sinon retourne le
   résultat. **Démarrer le worker avec `activities=[flaky, budget_status_activity, summarize_activity]`**
   (flaky à la place de `translate_chapter_activity` — même nom → le `ChapterWorkflow` dispatche dessus).
   Temporal retente (retry policy) ; à la 2e tentative `_is_finalized` est True → pas de nouvel appel LLM.
   Assert : `counter["n"] == 3` (pas 6), traductions finales == 2.
5. **`test_budget_stop_signal`** (time-skipping) : 2 `ArcInfo` (chapitres 1, 2), `arc_concurrency=1`,
   `gate=True`. Démarrer ; poller `state` jusqu'à `at_gate == True` ; `await handle.signal("stop")`.
   Le gate se débloque (`_stopped`) → `raise BudgetStopped` → le workflow échoue.
   Assert : `handle.result()` lève (attraper `Exception`, vérifier que c'est lié à `BudgetStopped` —
   peut être enveloppé dans `temporalio.exceptions.WorkflowFailureError`) ; en base, **seul le chapitre 1
   est traduit** (`len(Translation finale) == 2`, `counter["n"] == 3`).

### Nettoyage (fixture teardown)
`wt.cancel()` (si encore actif) ; `await env.shutdown()` ; `await engine.dispose()`.

## 4. API Temporal — LEÇONS VALIDÉES (spike, ne pas re-découvrir)

Spike de référence : `<local-repo>\AppData\Local\Temp\kilo\spike_wf.py` + `spike_main.py`
(hors dépôt). Résultat validé : crash du worker au gate → reprise → `result=6` (0+2+4 correct).

- **Le code workflow DOIT être dans un module importable réel** (pas `__main__`, pas d'effets de bord au
  module-level). La sandbox Temporal **ré-importe** le module workflow : un `asyncio.run(...)` au
  module-level re-exécuté → `RuntimeError`. D'où la séparation workflow (`factory/temporal/*.py`, purs)
  / runner (`app.py`) / tests.
- **Invocation workflow** : `client.start_workflow(BookWorkflow.run, args=[...], id=..., task_queue=...)`
  et `workflow.execute_child_workflow(ArcWorkflow.run, args=[...], id=...)` — passer la **référence de
  méthode + `args` séparés**. `BookWorkflow.run(1, 2)` (coroutine) **ÉCHOUE** (`missing 1 required
  positional argument` : `1` est lié à `self`).
- `workflow.execute_activity(fn, args=[...], start_to_close_timeout=..., retry_policy=...)`.
- `workflow.wait(fs, return_when="ALL_COMPLETED") -> tuple` de futures ; appeler `.result()` sur chaque.
  mypy : caster `cast("list[Any]", handles)` en entrée et `completed: Any`.
- `workflow.continue_as_new(args=(...))` — même workflow, nouveaux args. **Le client `handle.result()`
  suit la chaîne continue-as-new automatiquement.**
- `workflow.wait_condition(lambda: ...)` — attente déterministe ; un signal peut la débloquer.
- `@workflow.signal` / `@workflow.query` / `@workflow.run` / `@workflow.defn`.
- `WorkflowEnvironment.start_time_skipping()` — rapide, mémoire, **MAIS ne réassigne pas un worker mort**
  (après `wt.cancel()`, le worker 2 ne reçoit pas les workflow tasks → query « Timeout expired »).
- `WorkflowEnvironment.start_local()` — **vrai serveur embarqué** (Temporal CLI 1.9.1, Server 1.32.0,
  persistance mémoire, port aléatoire). **Gère correctement la reprise après mort de worker.** À utiliser
  pour le test de crash. Plus lent (~2–3 s de démarrage serveur).
- `Client.connect(address)` est une **coroutine** (`await`).
- `@activity.defn(fn, *, name=None, ...)` — `name` permet de renommer une activité (utile pour le test
  flaky : enregistrer la flaky sous le nom `translate_chapter_activity`).
- `RetryPolicy(initial_interval, backoff_coefficient, maximum_interval, maximum_attempts,
  non_retryable_error_types)`.
- Le gate du `BookWorkflow` est **après chaque lot SAUF le dernier** (avant `continue_as_new`). Avec
  2 arcs + concurrency=1 + gate=True : 1 gate (après le lot 1). Le test envoie 1 `resume`.

## 5. Stub LLM (réutiliser le handler M2)

Le handler dispatche sur le contenu du prompt système (voir
`tests/integration/test_translation_pipeline.py::_handler`). Pour M3, seul le **bloc traduction** est
exercé par le workflow (le pré-passe est fait au setup) :
- `prépare la traduction` (scène) → `{"register":"martial","speakers":[],"implicits":[],"references":[],"risk_segments":[]}`
- `traducteur littéraire` (traduction) → parse `== FENÊTRE SOURCE`, pour chaque `[(w1\.c\d+\.p\d+)]\s*(.+)`
  → `{"id": seg_id, "fr": "Lin Daiyu." si 林黛玉 dans source else "Il vint."}`
- `correcteur bilingue` (juge) → `{"issues":[],"confidence":0.9,"notes":"ok"}` (pas d'issues → pas de réparation)
- `Réparation ciblée` → (non appelé si pas d'issues)
Le setup (pré-passe) a aussi besoin de : `extracteur`, `guide de style`, `relecteur`, `conseil`,
`entité ambiguë` (mêmes réponses que M2). **Copier le `_handler` complet de M2** dans le test M3.
**Piège M2** : les traductions stub doivent avoir un ratio fr/zh dans les bornes (courtes : "Lin Daiyu.",
"Il vint.") sinon le contrôle `ratio` échoue → réparation → flaggé.

## 6. Décisions techniques clés (à respecter)

- **Invariant 1** : les workflows manipulent des **IDs uniquement** (`work_id`, `ArcInfo` d'IDs) ;
  l'agrégat final est lu en base (`summarize_activity`), pas accumulé dans le workflow (continue-as-new
  perd l'état).
- **Invariant 6** : idempotence — clé consultée avant tout appel LLM (passerelle) + chapitre finalisé
  sauté (`_is_finalized`). C'est ce qui rend la reprise après crash sûre (pas de doublon).
- **Reprise** : Temporal ré-exécute les activités incomplètes après crash ; l'idempotence application
  évite les doublons. Le test de crash (worker mort au gate) + le test flaky (activité re-exécutée)
  couvrent les deux aspects.
- **Budget → signaux** : `pause`/`resume`/`stop` sur le `BookWorkflow` ; `budget_status_activity` lit
  `Budget.status()` (en dev coût=0 → toujours `ok` ; le test pilote via les signaux `stop`/`resume`).
- **Concurrency bornée** : lots de `arc_concurrency` arcs en parallèle (`workflow.wait` ALL_COMPLETED),
  `continue-as-new` entre les lots.

## 7. Commandes

```powershell
# Depuis <local-repo>
$env:PYTHONIOENCODING="utf-8"
uv run --no-sync pytest -q                          # 159 verts actuellement (+ M3 à écrire)
uv run --no-sync mypy                               # clean
uv run --no-sync ruff check src tests               # clean
# Un seul test M3 (une fois écrit) :
uv run --no-sync pytest tests/integration/test_book_workflow.py -q
```

- Pas de dépôt git ici (`git status` → "not a git repository") : travailler directement sur les fichiers.
- `.env` (hors dépôt) : `OPENAI_APIKEY`, `OPENAI_URL`, `OPENAI_MODEL=unsloth/qwen3.8-27b` (non utilisé
  par les tests M3 — stub LLM uniquement).
- `temporalio==1.34.0` est déjà dans `pyproject.toml` (dépendance) et installé.

## 8. Points de vigilance / pièges déjà rencontrés

- **Sandbox Temporal** : code workflow pur (module réel, pas d'I/O ni `asyncio.run` au module-level).
- **Invocation** : méthode + `args` séparés (pas de coroutine) — §4.
- **Crash test** : `start_local()` obligatoire (time-skipping ne réattend pas un worker mort) — §4.
- **`deps` singleton** : définir `init_deps(...)` AVANT de démarrer le worker ; chaque test a son propre
  compteur (transport) → pas de fuite entre tests (pytest séquentiel).
- **F-strings** : pas de `'` dans une chaîne `'...'` (`d'arc`, `l'œuvre`) → SyntaxError (piège M1/M2).
- **Ratio fr/zh** : traductions stub courtes (sinon `ratio` échoue) — §5.
- **SQLite fichier** (pas mémoire) pour les activités concurrentes — §3.
- **mypy strict** sur le code de test aussi : annoter les fixtures, `cast` si besoin.
- `handle.result()` sur un workflow qui échoue lève (peut être `WorkflowFailureError`) — gérer dans le
  test budget-stop.
