"""Tests du client batch (Batch API) : JSONL, idempotence, journalisation, échecs.

Le transport est injectable : on teste l'aller-retour complet (construction du JSONL,
saut d'idempotence, parsing, journalisation `llm_calls`, remontée des échecs) sans réseau.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm.artifacts import ArtifactStore
from factory.llm.batch import BatchRequest
from factory.llm.roles import ModelsConfig, RoleConfig
from tests.helpers import build_batch_client, make_batch_transport, ok_batch_line


class A(BaseModel):
    a: int


def _messages() -> list[dict[str, str]]:
    return [{"role": "user", "content": "x"}]


async def test_batch_happy_path(session: AsyncSession, tmp_path: Path) -> None:
    def handler(line: dict) -> dict:
        return ok_batch_line(line["custom_id"], '{"a": 1}')

    client = build_batch_client(tmp_path, make_batch_transport(handler), run_id="run1")
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[
            BatchRequest(idempotency_key="k1", messages=_messages(), schema=A, prompt_version="v1"),
            BatchRequest(idempotency_key="k2", messages=_messages(), schema=A, prompt_version="v1"),
        ],
    )
    assert len(results) == 2 and not failures
    assert results["k1"][0].a == 1 and results["k2"][0].a == 1
    await session.commit()
    calls = (await session.execute(select(LlmCall))).scalars().all()
    assert len(calls) == 2
    by_key = {c.idempotency_key: c for c in calls}
    assert by_key["k1"].status == "ok"
    assert by_key["k1"].role == "extractor"
    assert by_key["k1"].model == "anthropic/claude-sonnet-4-5"
    assert by_key["k1"].prompt_version == "v1"
    assert by_key["k1"].run_id == "run1"
    assert by_key["k1"].input_tokens == 10 and by_key["k1"].output_tokens == 5
    assert by_key["k1"].payload_ref, "le payload doit être archivé"


async def test_batch_builds_jsonl(session: AsyncSession, tmp_path: Path) -> None:
    captured: list[dict] = []

    def handler(line: dict) -> dict:
        captured.append(line)
        return ok_batch_line(line["custom_id"], '{"a": 1}')

    client = build_batch_client(tmp_path, make_batch_transport(handler))
    await client.run(
        session=session,
        role="extractor",
        requests=[
            BatchRequest(
                idempotency_key="abc123",
                messages=_messages(),
                schema=A,
                temperature=0.0,
                max_tokens=128,
            )
        ],
    )
    line = captured[0]
    assert line["custom_id"] == "abc123", "custom_id = clé d'idempotence (invariant 1)"
    assert line["method"] == "POST"
    assert line["url"] == "/chat/completions"
    body = line["body"]
    assert body["model"] == "anthropic/claude-sonnet-4-5"
    assert body["messages"] == _messages()
    assert body["temperature"] == 0.0
    assert body["max_tokens"] == 128
    # Parité sync (invariant 9) : un schéma contraint le décodeur par function
    # calling, pas par `response_format: json_object`.
    assert "response_format" not in body
    fn = body["tools"][0]["function"]
    assert fn["name"] == "extractor_output"
    assert body["tool_choice"] == {
        "type": "function",
        "function": {"name": "extractor_output"},
    }


async def test_batch_idempotency_skips_done(session: AsyncSession, tmp_path: Path) -> None:
    artifacts = ArtifactStore(tmp_path)
    sha = artifacts.store({"parsed": {"a": 42}, "raw": '{"a": 42}'})
    session.add(
        LlmCall(
            role="extractor",
            model="anthropic/claude-sonnet-4-5",
            idempotency_key="done",
            payload_ref=sha,
            status="ok",
        )
    )
    await session.commit()
    calls = 0

    def handler(line: dict) -> dict:
        nonlocal calls
        calls += 1
        return ok_batch_line(line["custom_id"], '{"a": 7}')

    client = build_batch_client(tmp_path, make_batch_transport(handler))
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[
            BatchRequest(idempotency_key="done", messages=_messages(), schema=A),
            BatchRequest(idempotency_key="new", messages=_messages(), schema=A),
        ],
    )
    assert calls == 1, "seule la clé non traitée doit être soumise au lot"
    assert results["done"][0].a == 42, "le succès antérieur est repris du cache"
    assert results["new"][0].a == 7
    assert not failures


async def test_batch_no_pending_no_transport(session: AsyncSession, tmp_path: Path) -> None:
    artifacts = ArtifactStore(tmp_path)
    sha = artifacts.store({"parsed": {"a": 1}, "raw": '{"a": 1}'})
    session.add(
        LlmCall(role="extractor", model="m", idempotency_key="k1", payload_ref=sha, status="ok")
    )
    await session.commit()

    async def never(lines: list[dict]) -> list[dict]:
        raise AssertionError(f"transport batch appelé de façon inattendue ({len(lines)})")

    client = build_batch_client(tmp_path, never)
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
    )
    assert results["k1"][0].a == 1 and not failures


async def test_batch_partial_failure(session: AsyncSession, tmp_path: Path) -> None:
    def handler(line: dict) -> dict:
        if line["custom_id"] == "bad":
            return {
                "custom_id": "bad",
                "response": {"status_code": 500, "body": {"error": {"message": "erreur interne"}}},
                "error": None,
            }
        return ok_batch_line(line["custom_id"], '{"a": 1}')

    client = build_batch_client(tmp_path, make_batch_transport(handler))
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[
            BatchRequest(idempotency_key="good", messages=_messages(), schema=A),
            BatchRequest(idempotency_key="bad", messages=_messages(), schema=A),
        ],
    )
    assert set(results) == {"good"}
    assert set(failures) == {"bad"}
    assert "erreur interne" in failures["bad"]
    await session.commit()
    calls = {
        c.idempotency_key: c for c in (await session.execute(select(LlmCall))).scalars().all()
    }
    assert set(calls) == {"good", "bad"}, "l'échec est journalisé (invariant 9)"
    assert calls["good"].status == "ok"
    assert calls["bad"].status == "error", "la tentative échouée porte status=error"
    assert calls["bad"].payload_ref is None, "l'échec n'est jamais un cache"


async def test_batch_missing_response_line(session: AsyncSession, tmp_path: Path) -> None:
    async def drop_one(lines: list[dict]) -> list[dict]:
        return [
            ok_batch_line(line["custom_id"], '{"a": 1}')
            for line in lines
            if line["custom_id"] != "gone"
        ]

    client = build_batch_client(tmp_path, drop_one)
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[
            BatchRequest(idempotency_key="keep", messages=_messages(), schema=A),
            BatchRequest(idempotency_key="gone", messages=_messages(), schema=A),
        ],
    )
    assert set(results) == {"keep"}
    assert set(failures) == {"gone"}
    assert "absente" in failures["gone"]


async def test_batch_json_mode_off_omits_response_format(session: AsyncSession, tmp_path: Path) -> None:
    captured: list[dict] = []

    def handler(line: dict) -> dict:
        captured.append(line)
        return ok_batch_line(line["custom_id"], '{"a": 1}')

    client = build_batch_client(tmp_path, make_batch_transport(handler), json_mode=False)
    await client.run(
        session=session,
        role="extractor",
        requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
    )
    # Parité sync : la sortie structurée par tools est indépendante de `json_mode`.
    assert "response_format" not in captured[0]["body"]
    assert "tools" in captured[0]["body"]


async def test_batch_reasoning_in_body(session: AsyncSession, tmp_path: Path) -> None:
    """Mêmes leviers de raisonnement que la voie synchrone (invariant 9)."""
    captured: list[dict] = []

    def handler(line: dict) -> dict:
        captured.append(line)
        return ok_batch_line(line["custom_id"], '{"a": 1}')

    models = ModelsConfig(
        version=1,
        roles={
            "extractor": RoleConfig(model="m/extractor", thinking=False),
            "translator": RoleConfig(model="m/translator", thinking=True, reasoning_effort="mid"),
        },
    )
    client = build_batch_client(tmp_path, make_batch_transport(handler), models=models)
    await client.run(
        session=session,
        role="extractor",
        requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
    )
    await client.run(
        session=session,
        role="translator",
        requests=[BatchRequest(idempotency_key="k2", messages=_messages(), schema=A)],
    )
    body_off = captured[0]["body"]
    body_on = captured[1]["body"]
    assert body_off["metadata"] == {"enable_thinking": "false"}
    assert "reasoning_effort" not in body_off, "aucun effort non configuré dans la requête"
    assert body_on["reasoning_effort"] == "medium"
    assert body_on["metadata"] == {"enable_thinking": "true"}


async def test_batch_max_token_from_role(session: AsyncSession, tmp_path: Path) -> None:
    """`max_token` du rôle comble la requête sans plafond explicite ; la valeur
    explicite de la requête reste prioritaire (même résolution que la voie
    synchrone, invariant 9)."""
    captured: list[dict] = []

    def handler(line: dict) -> dict:
        captured.append(line)
        return ok_batch_line(line["custom_id"], '{"a": 1}')

    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e", max_token=2048)},
    )
    client = build_batch_client(tmp_path, make_batch_transport(handler), models=models)
    await client.run(
        session=session,
        role="extractor",
        requests=[
            BatchRequest(idempotency_key="k1", messages=_messages(), schema=A),
            BatchRequest(idempotency_key="k2", messages=_messages(), schema=A, max_tokens=128),
        ],
    )
    assert captured[0]["body"]["max_tokens"] == 2048, "rôle comble la requête sans plafond"
    assert captured[1]["body"]["max_tokens"] == 128, "la valeur explicite reste prioritaire"


async def test_batch_schema_mismatch_is_failure(session: AsyncSession, tmp_path: Path) -> None:
    def handler(line: dict) -> dict:
        return ok_batch_line(line["custom_id"], '{"b": 1}')

    # Sans repli ni retry (1 tour) : la non-conformité est journalisée telle quelle.
    client = build_batch_client(
        tmp_path,
        make_batch_transport(handler),
        models=ModelsConfig(version=1, roles={"extractor": RoleConfig(model="m/e")}),
    )
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
        max_attempts=1,
    )
    assert not results
    assert "non conforme" in failures["k1"]
    await session.commit()
    calls = (await session.execute(select(LlmCall))).scalars().all()
    assert len(calls) == 1, "la tentative non conforme est journalisée (invariant 9)"
    assert calls[0].status == "error"
    assert calls[0].payload_ref is None, "l'échec n'est jamais un cache"


async def test_batch_retries_and_fallback_like_sync(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Parité sync (invariant 9) : retries par modèle, puis chaîne de repli."""
    models_seen: list[str] = []

    def handler(line: dict) -> dict:
        models_seen.append(line["body"]["model"])
        return {
            "custom_id": line["custom_id"],
            "response": {"status_code": 500, "body": {"error": {"message": "panne"}}},
            "error": None,
        }

    client = build_batch_client(tmp_path, make_batch_transport(handler))
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
        max_attempts=2,
    )
    assert not results and set(failures) == {"k1"}
    # 2 tentatives sur le modèle principal, puis 2 sur le repli — même chaîne
    # que la voie synchrone (`models_to_try` × `max_attempts`).
    assert models_seen == [
        "anthropic/claude-sonnet-4-5",
        "anthropic/claude-sonnet-4-5",
        "openai/gpt-5",
        "openai/gpt-5",
    ]
    await session.commit()
    calls = (await session.execute(select(LlmCall))).scalars().all()
    assert len(calls) == 4, "chaque tentative échouée est journalisée (invariant 9)"
    assert {c.model for c in calls} == {"anthropic/claude-sonnet-4-5", "openai/gpt-5"}
    assert all(c.status == "error" for c in calls)


async def test_batch_tool_calls_extracted(session: AsyncSession, tmp_path: Path) -> None:
    """Parité sync : l'instance revient en `tool_calls[0].function.arguments`."""

    def handler(line: dict) -> dict:
        return {
            "id": "chatcmpl-1",
            "custom_id": line["custom_id"],
            "response": {
                "status_code": 200,
                "body": {
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "extractor_output",
                                            "arguments": '{"a": 3}',
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            },
            "error": None,
        }

    client = build_batch_client(tmp_path, make_batch_transport(handler))
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
    )
    assert not failures
    assert results["k1"][0].a == 3


async def test_batch_failure_is_resubmitted(session: AsyncSession, tmp_path: Path) -> None:
    """Une clé en échec journalisée `error` est re-soumise (seules les clés `ok` sont reprises)."""
    state = {"fail": True, "calls": 0}

    def handler(line: dict) -> dict:
        state["calls"] += 1
        if state["fail"]:
            return {
                "custom_id": line["custom_id"],
                "response": {"status_code": 500, "body": {"error": {"message": "panne"}}},
                "error": None,
            }
        return ok_batch_line(line["custom_id"], '{"a": 1}')

    # Sans repli ni retry (1 tour) : isole la sémantique de reprise idempotente.
    client = build_batch_client(
        tmp_path,
        make_batch_transport(handler),
        models=ModelsConfig(version=1, roles={"extractor": RoleConfig(model="m/e")}),
    )
    req = BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)
    _results, failures = await client.run(
        session=session, role="extractor", requests=[req], max_attempts=1
    )
    assert set(failures) == {"k1"}
    state["fail"] = False
    results, failures = await client.run(
        session=session, role="extractor", requests=[req], max_attempts=1
    )
    assert results["k1"][0].a == 1 and not failures
    assert state["calls"] == 2, "l'échec antérieur n'est pas un cache : la clé est re-soumise"
    await session.commit()
    by_status = [c.status for c in (await session.execute(select(LlmCall))).scalars().all()]
    assert sorted(by_status) == ["error", "ok"]
