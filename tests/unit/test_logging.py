"""Journalisation console du backend — stdout, niveau `FACTORY_LOG_LEVEL`, idempotence.

Le conteneur n'observe que stdout/stderr (`docker compose logs web worker`) : la
racine de `logging` doit y être branchée au niveau `FACTORY_LOG_LEVEL`, sans
doublon si le démarrage la configure plusieurs fois, et sans état résiduel
après le test (les handlers posés sont retirés par la fixture).
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator

import pytest

from factory.logging import configure_logging

_MARKER = "_factory_stdout"


@pytest.fixture
def root() -> Iterator[logging.Logger]:
    """Racine isolée : handlers et niveau restaurés à la sortie du test."""
    logger = logging.getLogger()
    handlers = list(logger.handlers)
    level = logger.level
    yield logger
    for handler in list(logger.handlers):
        if handler not in handlers:
            logger.removeHandler(handler)
    logger.setLevel(level)


def _console_handlers(logger: logging.Logger) -> list[logging.Handler]:
    return [h for h in logger.handlers if getattr(h, _MARKER, False)]


def test_branche_la_racine_sur_stdout(root: logging.Logger) -> None:
    configure_logging("DEBUG")

    handlers = _console_handlers(root)
    assert len(handlers) == 1
    assert isinstance(handlers[0], logging.StreamHandler)
    assert handlers[0].stream is sys.stdout
    assert root.level == logging.DEBUG


def test_idempotent_sans_doublon(root: logging.Logger) -> None:
    configure_logging("INFO")
    configure_logging("WARNING")

    assert len(_console_handlers(root)) == 1
    assert root.level == logging.WARNING


def test_alias_accepte_et_niveau_inconnu_refuse(root: logging.Logger) -> None:
    configure_logging("warn")
    assert root.level == logging.WARNING

    with pytest.raises(ValueError, match="FACTORY_LOG_LEVEL"):
        configure_logging("debugg")
    # L'appel refusé ne configure rien (ni handler en plus, ni niveau modifié).
    assert len(_console_handlers(root)) == 1
    assert root.level == logging.WARNING


def test_record_atteint_la_console(root: logging.Logger, capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")

    logging.getLogger("factory.test.console").info("ligne vers stdout")

    assert "ligne vers stdout" in capsys.readouterr().out
