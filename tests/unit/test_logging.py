"""Backend console logging - stdout, `FACTORY_LOG_LEVEL` level, idempotence.

The container only observes stdout/stderr (`docker compose logs web worker`): the
`logging` root must be wired there at the `FACTORY_LOG_LEVEL` level, without
duplication if startup configures it several times, and without residual state
after the test (the handlers set are removed by the fixture).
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
    """Isolated root: handlers and level restored on test exit."""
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
    # The refused call configures nothing (no extra handler, no changed level).
    assert len(_console_handlers(root)) == 1
    assert root.level == logging.WARNING


def test_record_atteint_la_console(root: logging.Logger, capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")

    logging.getLogger("factory.test.console").info("ligne vers stdout")

    assert "ligne vers stdout" in capsys.readouterr().out
