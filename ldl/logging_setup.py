"""Configuração de logging estruturado (arquivo rotativo + console opcional)."""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

LOGGER_NAME = "ldl"
_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"


def setup_logging(log_path: Path | None = None, *, level: int = logging.INFO, console: bool = True) -> logging.Logger:
    """Configura e devolve o logger raiz do pacote.

    A função é idempotente: chamadas repetidas apenas ajustam o nível, sem
    duplicar *handlers* (importante na GUI, que reindexa várias vezes).

    Args:
        log_path: caminho do arquivo de log; ``None`` desabilita o arquivo.
        level: nível mínimo registrado.
        console: se ``True``, também escreve no ``stderr``.
    """
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False

    formatter = logging.Formatter(_FORMAT, datefmt=_DATEFMT)

    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        resolved = str(log_path.resolve())
        already = any(
            isinstance(h, logging.handlers.RotatingFileHandler) and getattr(h, "baseFilename", "") == resolved
            for h in logger.handlers
        )
        if not already:
            file_handler = logging.handlers.RotatingFileHandler(
                log_path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)

    if console and not any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for h in logger.handlers):
        stream = logging.StreamHandler()
        stream.setFormatter(formatter)
        logger.addHandler(stream)

    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Devolve um logger filho de ``ldl``."""
    return logging.getLogger(f"{LOGGER_NAME}.{name}" if name else LOGGER_NAME)
