"""Registro de extratores: mapeia extensão -> implementação."""

from __future__ import annotations

from pathlib import Path

from .base import Extractor
from .pdf import PdfExtractor
from .spreadsheet import CsvExtractor, SpreadsheetExtractor
from .text import TxtExtractor

#: Instâncias são sem estado e podem ser compartilhadas entre threads.
_EXTRACTORS: tuple[Extractor, ...] = (
    SpreadsheetExtractor(),
    CsvExtractor(),
    PdfExtractor(),
    TxtExtractor(),
)

_BY_SUFFIX: dict[str, Extractor] = {}
for _extractor in _EXTRACTORS:
    for _suffix in getattr(_extractor, "suffixes", ()):
        _BY_SUFFIX[_suffix] = _extractor


def get_extractor(path: Path | str) -> Extractor | None:
    """Devolve o extrator para o caminho informado (ou ``None``)."""
    suffix = Path(path).suffix.lower()
    return _BY_SUFFIX.get(suffix)


def supported_extensions() -> frozenset[str]:
    """Conjunto de extensões reconhecidas, em minúsculas e com ponto."""
    return frozenset(_BY_SUFFIX)
