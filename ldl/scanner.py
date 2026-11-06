"""Varredura de diretórios com ``pathlib``/``os.scandir``.

Regras de poda:
    * diretórios técnicos (``.git``, ``node_modules``, ``__pycache__``…) e os
      informados em ``Config.extra_excluded_dirs``;
    * arquivos ocultos/sistema, quando ``Config.include_hidden`` é falso;
    * temporários do Office (``~$relatorio.xlsx``);
    * extensões fora de ``Config``/registro de extratores.

A varredura devolve caminhos ordenados (ordem estável entre execuções), o que
mantém o progresso e os logs previsíveis.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .config import IGNORED_NAME_PATTERNS, Config
from .extractors import supported_extensions
from .logging_setup import get_logger

logger = get_logger("scanner")

#: Atributos do Windows que marcam arquivos ocultos ou de sistema.
_HIDDEN_FLAGS = 0x2 | 0x4


@dataclass(slots=True)
class ScannedFile:
    """Arquivo candidato à indexação."""

    path: Path
    size_bytes: int
    mtime: float


def _is_hidden(entry: os.DirEntry[str]) -> bool:
    """Verifica atributo oculto no Windows ou nome iniciado por ponto."""
    if entry.name.startswith("."):
        return True
    try:
        attributes = entry.stat(follow_symlinks=False).st_file_attributes
    except (OSError, AttributeError):
        return False
    return bool(attributes & _HIDDEN_FLAGS)


def iter_files(config: Config) -> Iterator[ScannedFile]:
    """Percorre a árvore de ``config.root`` e produz arquivos suportados.

    Não levanta exceção para diretórios inacessíveis: registra aviso em log e
    continua, comportamento necessário em pastas de rede com permissões mistas.
    """
    root = config.root
    if not root.exists():
        raise FileNotFoundError(f"Pasta de origem inexistente: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"O caminho não é uma pasta: {root}")

    allowed = supported_extensions()
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError as exc:
            logger.warning("Sem acesso a %s: %s", current, exc)
            continue

        for entry in entries:
            try:
                is_dir = entry.is_dir(follow_symlinks=config.follow_symlinks)
            except OSError:
                continue

            if is_dir:
                if not config.recursive:
                    continue
                if config.is_excluded_dir(entry.name):
                    continue
                if not config.include_hidden and _is_hidden(entry):
                    continue
                if config.is_internal_path(Path(entry.path)):
                    continue
                stack.append(Path(entry.path))
                continue

            suffix = Path(entry.name).suffix.lower()
            if suffix not in allowed:
                continue
            if any(entry.name.lower().startswith(pattern) for pattern in IGNORED_NAME_PATTERNS):
                continue
            if not config.include_hidden and _is_hidden(entry):
                continue
            if config.is_internal_path(Path(entry.path)):
                continue
            try:
                stat = entry.stat()
            except OSError as exc:
                logger.warning("Não foi possível ler %s: %s", entry.path, exc)
                continue
            if stat.st_size == 0:
                logger.info("Ignorando arquivo vazio: %s", entry.path)
                continue
            yield ScannedFile(Path(entry.path), stat.st_size, stat.st_mtime)


def scan(config: Config) -> list[Path]:
    """Devolve a lista ordenada de arquivos a indexar."""
    files = sorted((item.path for item in iter_files(config)), key=lambda p: str(p).lower())
    logger.info("Varredura de %s encontrou %d arquivo(s).", config.root, len(files))
    return files


def quick_hash(path: Path, *, sample_bytes: int = 256 * 1024) -> str:
    """Hash barato (SHA-1 de início + fim + tamanho) para detectar mudanças.

    Para relatórios grandes, ler o arquivo inteiro a cada execução seria caro;
    amostrar as pontas captura edições e substituições na prática. O ``mtime`` e
    o tamanho também são considerados antes deste cálculo.
    """
    size = path.stat().st_size
    digest = hashlib.sha1()
    digest.update(str(size).encode("ascii"))
    with path.open("rb") as handle:
        digest.update(handle.read(sample_bytes))
        if size > sample_bytes:
            handle.seek(-sample_bytes, os.SEEK_END)
            digest.update(handle.read(sample_bytes))
    return digest.hexdigest()
