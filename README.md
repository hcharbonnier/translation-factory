# translation-factory

Pipeline de traduction automatique de web-novels, de toute langue source vers toute langue
cible, piloté par un orchestrateur durable. La paire chinoise (simplifié/traditionnel) →
française est le cas de référence ; les profils de langue (`factory/languages.py`)
généralisent les règles d'ingestion, de QA et d'export à toute autre paire. Objectif : une
traduction de qualité éditoriale, reproductible et comparable à une traduction humaine
(provenance complète, ablations possibles).

## Documents

- `docs/architecture.md` — architecture complète (décisions, modèle de données, jalons).
- `docs/implementation-plan.md` — plan d'implémentation SOTA, module par module.
- `docs/export-format.md` — format d'export EPUB (TOC, ancres) et schéma JSONL.
- `docs/CHECKLIST.md` — avancement par jalon M0–M6.

## Démarrage (développement)

Prérequis : [uv](https://docs.astral.sh/uv/), Python 3.12 (géré par uv).

```bash
uv sync --all-groups          # installe l'environnement (voir uv.lock)
cp .env.example .env          # puis éditer les valeurs
uv run pytest                 # tests unit + intégration (SQLite, sans LLM)
uv run ruff check src tests   # lint
uv run mypy                   # typage strict
```

Ingestion d'une œuvre (M0) :

```bash
uv run translate-factory ingest data/mon-oeuvre.txt                 # langue source détectée
uv run translate-factory ingest data/novel.txt --source-lang en --target-lang fr
uv run translate-factory status
```

Export EPUB + JSONL, et glossaire herite d'une serie litteraire :

```bash
uv run translate-factory export <work_id>
uv run translate-factory export-glossary <work_id>                    # JSON + CSV
uv run translate-factory export-glossary <work_id> --format json --output out/
```

`export-glossary` (S12.2) projette les decisions de la bible : entrees locales et
entrees heritees (`auteur="inherited"`, provenance `origin_work_id` /
`origin_ref_id`). L'export est deterministe et sans impact sur les hashes de
traduction.

## Déploiement

`docker-compose.yml` : `temporal`, `temporal-ui`, `postgres` (bases `temporal` +
`factory`), `worker`, `cli`, `web`. Aucun composant LLM : les services pointent
des API de modèles **distantes**, configurées uniquement dans la webui (écran
« Modèles » : backends, modèles, rôles — clés chiffrées en base). Les secrets
d'amorçage passent par `.env` (hors dépôt).

## Structure

Voir `docs/implementation-plan.md` §1. Code dans `src/factory/`, tests dans `tests/`.
