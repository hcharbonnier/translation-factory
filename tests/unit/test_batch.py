"""Tests du client batch (Batch API) : JSONL, idempotence, journalisation, échecs.

Le transport est injectable : on teste l'aller-retour complet (construction du JSONL,
saut d'idempotence, parsing, journalisation `llm_calls`, remontée des échecs) sans réseau.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm.artifacts import ArtifactStore
from factory.llm.batch import BatchClient, BatchError, BatchRequest
from factory.llm.budget import Budget
from factory.llm.roles import ModelPrice, ModelsConfig, RoleConfig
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


async def test_batch_uses_role_output_mode(session: AsyncSession, tmp_path: Path) -> None:
    """Parité sync (invariant 9) : le lot porte le transport de sortie du rôle.

    `json_schema` : le schéma strict part dans `response_format` (aucun *tool
    call* requis) ; `tool_call` : comportement historique.
    """
    captured: list[dict] = []

    def handler(line: dict) -> dict:
        captured.append(line)
        return ok_batch_line(line["custom_id"], '{"a": 1}')

    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e", output_mode="json_schema")},
    )
    client = build_batch_client(tmp_path, make_batch_transport(handler), models=models)
    await client.run(
        session=session,
        role="extractor",
        requests=[
            BatchRequest(idempotency_key="k1", messages=_messages(), schema=A, prompt_version="v1")
        ],
    )
    body = captured[0]["body"]
    assert "tools" not in body
    response_format = body["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["schema"]["required"] == ["a"]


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
    # Vocabulaire unifié (OpenRouter) : la voie lot porte les mêmes leviers que la
    # voie synchrone (symétrie, invariant 9).
    assert body_off["reasoning"] == {"enabled": False}
    assert body_on["reasoning"] == {"enabled": True, "effort": "medium"}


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


def _single_model() -> ModelsConfig:
    """Modèle unique (sans repli) : comptes de tentatives prévisibles."""
    return ModelsConfig(version=1, roles={"extractor": RoleConfig(model="m/e")})


async def test_batch_null_usage_tokens_degrade(session: AsyncSession, tmp_path: Path) -> None:
    """Usage à `null` dans une ligne de sortie : tokens à 0, jamais d'exception
    (parité sync : `parse_usage` tolérant, la ligne est journalisée `ok`)."""

    def handler(line: dict) -> dict:
        out = ok_batch_line(line["custom_id"], '{"a": 1}')
        out["response"]["body"]["usage"] = {
            "prompt_tokens": None,
            "completion_tokens": None,
            "prompt_tokens_details": {"cached_tokens": None},
        }
        return out

    client = build_batch_client(tmp_path, make_batch_transport(handler))
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
    )
    assert results["k1"][0].a == 1 and not failures
    await session.commit()
    row = (await session.execute(select(LlmCall))).scalars().one()
    assert row.status == "ok"
    assert row.input_tokens == 0 and row.output_tokens == 0 and row.cached_tokens == 0


async def test_batch_tool_call_null_function_is_failure_and_fallback_proceeds(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Tool call `"function": null` : réponse non exploitable → échec journalisé
    (avec l'usage réel de la réponse 200), puis le repli sert la réponse."""

    def handler(line: dict) -> dict:
        if line["body"]["model"] == "m/e":
            return {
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
                                        {"id": "c1", "type": "function", "function": None}
                                    ],
                                },
                            }
                        ],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                    },
                },
                "error": None,
            }
        return ok_batch_line(line["custom_id"], '{"a": 2}')

    models = ModelsConfig(version=1, roles={"extractor": RoleConfig(model="m/e", fallback="m/f")})
    client = build_batch_client(tmp_path, make_batch_transport(handler), models=models)
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
        max_attempts=1,
    )
    assert results["k1"][0].a == 2 and not failures, "le repli a répondu"
    await session.commit()
    rows = (await session.execute(select(LlmCall).order_by(LlmCall.id))).scalars().all()
    assert [row.status for row in rows] == ["error", "ok"]
    assert rows[0].model == "m/e"
    assert rows[0].input_tokens == 10 and rows[0].output_tokens == 5, (
        "l'usage réel de la réponse 200 est journalisé même sur échec"
    )


@pytest.mark.parametrize(
    "line",
    [
        {"custom_id": "k1", "response": {"status_code": "abc", "body": {}}},
        {"custom_id": "k1", "response": {"status_code": 200, "body": {"choices": []}}},
        {"custom_id": "k1", "response": {"status_code": 200, "body": {"choices": [{"message": None}]}}},
    ],
    ids=["bad-status", "empty-choices", "null-message"],
)
async def test_batch_malformed_lines_are_logged_not_raised(
    session: AsyncSession, tmp_path: Path, line: dict
) -> None:
    """Structures de réponse inattendues (`int(status_code)`, `choices`, message) :
    échec journalisé `status="error"`, jamais d'exception qui tue le lot."""

    def handler(request_line: dict) -> dict:
        return {"id": "r1", "error": None, **line}

    client = build_batch_client(tmp_path, make_batch_transport(handler), models=_single_model())
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
        max_attempts=1,
    )
    assert not results
    assert failures["k1"]
    await session.commit()
    row = (await session.execute(select(LlmCall))).scalars().one()
    assert row.status == "error"
    assert row.payload_ref is None, "l'échec n'est jamais un cache"


async def test_batch_error_row_records_consumed_usage(session: AsyncSession, tmp_path: Path) -> None:
    """Finding 4 : l'usage réel d'une réponse HTTP 200 en échec de parsing est
    journalisé (tokens + coût avec remise batch), comme la voie synchrone."""

    def handler(line: dict) -> dict:
        return ok_batch_line(line["custom_id"], '{"b": 1}')  # schéma non conforme, usage 10/5

    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="m/e")},
        prices={"m/e": ModelPrice(input_per_mtok=1.0, output_per_mtok=2.0)},
    )
    client = build_batch_client(tmp_path, make_batch_transport(handler), models=models)
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
        max_attempts=1,
    )
    assert not results and "non conforme" in failures["k1"]
    await session.commit()
    row = (await session.execute(select(LlmCall))).scalars().one()
    assert row.status == "error"
    assert row.input_tokens == 10 and row.output_tokens == 5, "usage consommé journalisé"
    # (10×1.0 + 5×2.0) / 1e6 × 0.5 (remise batch)
    assert row.cost_usd == pytest.approx(10.0 / 1_000_000.0)


async def test_batch_bible_version_logged(session: AsyncSession, tmp_path: Path) -> None:
    """Le `bible_version` de la requête est journalisé sur chaque ligne (invariant 2/9)."""

    def handler(line: dict) -> dict:
        if line["custom_id"] == "bad":
            return {
                "custom_id": "bad",
                "response": {"status_code": 500, "body": {"error": {"message": "panne"}}},
                "error": None,
            }
        return ok_batch_line(line["custom_id"], '{"a": 1}')

    client = build_batch_client(tmp_path, make_batch_transport(handler), models=_single_model())
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[
            BatchRequest(idempotency_key="good", messages=_messages(), schema=A, bible_version=2),
            BatchRequest(idempotency_key="bad", messages=_messages(), schema=A, bible_version=2),
        ],
        max_attempts=1,
    )
    assert set(results) == {"good"} and set(failures) == {"bad"}
    await session.commit()
    rows = (await session.execute(select(LlmCall))).scalars().all()
    assert len(rows) == 2
    assert all(row.bible_version == 2 for row in rows), "succès ET échec portent la version"


async def test_batch_dispatch_failure_logs_rows_and_raises_batch_error(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Échec terminal du dispatch : chaque requête en vol est journalisée
    `status="error"` puis `BatchError` est levée — jamais l'exception brute."""

    async def broken_transport(lines: list[dict]) -> list[dict]:
        raise httpx.ConnectError("backend injoignable")

    client = build_batch_client(tmp_path, broken_transport)
    with pytest.raises(BatchError, match="backend injoignable") as excinfo:
        await client.run(
            session=session,
            role="extractor",
            requests=[
                BatchRequest(idempotency_key="k1", messages=_messages(), schema=A),
                BatchRequest(idempotency_key="k2", messages=_messages(), schema=A),
            ],
            max_attempts=1,
        )
    assert not isinstance(excinfo.value, httpx.HTTPError), "l'erreur httpx est enveloppée"
    await session.commit()
    rows = (await session.execute(select(LlmCall).order_by(LlmCall.id))).scalars().all()
    assert len(rows) == 2, "chaque requête en vol est journalisée (invariant 9)"
    assert all(row.status == "error" and row.payload_ref is None for row in rows)
    assert {row.idempotency_key for row in rows} == {"k1", "k2"}


def _patch_batch_http(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    """Remplace le constructeur `httpx.AsyncClient` du client batch (MockTransport)."""
    real_client = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


def _http_batch_client(tmp_path: Path) -> BatchClient:
    """Client batch sur le chemin httpx réel (upload → batch → polling → téléchargement)."""
    return BatchClient(
        models=_single_model(),
        artifacts=ArtifactStore(tmp_path),
        budget=Budget(limit_usd=1000.0, run_id=None),
        base_url="http://stub",
        poll_interval=0.0,
    )


async def test_batch_http_upload_failure_raises_batch_error(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`up.raise_for_status()` : `BatchError` (pas d'exception httpx brute) +
    lignes `status="error"` pour les requêtes en vol."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="upload en panne")

    _patch_batch_http(monkeypatch, handler)
    client = _http_batch_client(tmp_path)
    with pytest.raises(BatchError, match="dispatch"):
        await client.run(
            session=session,
            role="extractor",
            requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
            max_attempts=1,
        )
    await session.commit()
    row = (await session.execute(select(LlmCall))).scalars().one()
    assert row.status == "error" and row.idempotency_key == "k1"


async def test_batch_http_terminal_status_raises_batch_error(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Statut terminal autre que `completed` : `BatchError` + lignes d'erreur."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/files":
            return httpx.Response(200, json={"id": "f1"})
        if request.method == "POST" and path == "/batches":
            return httpx.Response(200, json={"id": "b1"})
        if path == "/batches/b1":
            return httpx.Response(200, json={"status": "expired"})
        raise AssertionError(f"requête inattendue : {request.method} {path}")

    _patch_batch_http(monkeypatch, handler)
    client = _http_batch_client(tmp_path)
    with pytest.raises(BatchError, match="terminé en"):
        await client.run(
            session=session,
            role="extractor",
            requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
            max_attempts=1,
        )
    await session.commit()
    row = (await session.execute(select(LlmCall))).scalars().one()
    assert row.status == "error"


async def test_batch_http_download_failure_logs_rows(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lot `completed` mais téléchargement en panne : la requête payée est
    journalisée `status="error"` (provenance conservée) puis `BatchError`."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/files":
            return httpx.Response(200, json={"id": "f1"})
        if request.method == "POST" and path == "/batches":
            return httpx.Response(200, json={"id": "b1"})
        if path == "/batches/b1":
            return httpx.Response(200, json={"status": "completed", "output_file_id": "out1"})
        if path == "/files/out1/content":
            return httpx.Response(500, text="download en panne")
        raise AssertionError(f"requête inattendue : {request.method} {path}")

    _patch_batch_http(monkeypatch, handler)
    client = _http_batch_client(tmp_path)
    with pytest.raises(BatchError, match="dispatch"):
        await client.run(
            session=session,
            role="extractor",
            requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
            max_attempts=1,
        )
    await session.commit()
    row = (await session.execute(select(LlmCall))).scalars().one()
    assert row.status == "error" and row.idempotency_key == "k1", (
        "la requête payée puis perdue au téléchargement est journalisée"
    )


async def test_batch_http_finalizing_is_still_in_flight(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`finalizing` n'est pas un statut terminal : le polling continue jusqu'à
    `completed` (sinon un lot en cours de finalisation serait traité en échec)."""
    polls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/files":
            return httpx.Response(200, json={"id": "f1"})
        if request.method == "POST" and path == "/batches":
            return httpx.Response(200, json={"id": "b1"})
        if path == "/batches/b1":
            polls["n"] += 1
            if polls["n"] == 1:
                return httpx.Response(200, json={"status": "finalizing"})
            return httpx.Response(200, json={"status": "completed", "output_file_id": "out1"})
        if path == "/files/out1/content":
            out = ok_batch_line("k1", '{"a": 1}')
            return httpx.Response(200, text=json.dumps(out))
        raise AssertionError(f"requête inattendue : {request.method} {path}")

    _patch_batch_http(monkeypatch, handler)
    client = _http_batch_client(tmp_path)
    results, failures = await client.run(
        session=session,
        role="extractor",
        requests=[BatchRequest(idempotency_key="k1", messages=_messages(), schema=A)],
        max_attempts=1,
    )
    assert results["k1"][0].a == 1 and not failures
    assert polls["n"] >= 2, "`finalizing` a été repollé jusqu'à `completed`"
    await session.commit()
    row = (await session.execute(select(LlmCall))).scalars().one()
    assert row.status == "ok"
