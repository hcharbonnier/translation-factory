# translation-factory

Pipeline de traduction automatique de web-novels chinois (simplifié/traditionnel) vers le
français, piloté par un orchestrateur durable. Objectif : une traduction de qualité
éditoriale, reproductible et comparable à une traduction humaine (provenance complète,
ablations possibles).

## Documents

- `docs/architecture.md` — architecture complète (décisions, modèle de données, jalons).
- `docs/implementation-plan.md` — plan d'implémentation SOTA, module par module.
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
uv run translate-factory ingest data/mon-oeuvre.txt
uv run translate-factory status
```

## Déploiement

`docker-compose.yml` : `temporal`, `temporal-ui`, `postgres` (bases `temporal` +
`factory`), `litellm`, `worker`, `cli`. Les secrets passent par `.env` (hors dépôt).

## Structure

Voir `docs/implementation-plan.md` §1. Code dans `src/factory/`, tests dans `tests/`.
