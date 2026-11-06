"""Extração de arquivos texto simples (``.txt``).

Além do texto corrido, tenta reconhecer conteúdo delimitado (``;``, tab, ``|``)
e, quando a estrutura é consistente, grava também uma tabela — útil para
relatórios exportados por sistemas legados.
"""

from __future__ import annotations

from pathlib import Path

from ..models import ExtractionResult, TextBlock
from .base import BaseExtractor
from .spreadsheet import read_text_lines, sniff_has_header, text_stream_to_table

_MAX_TEXT_CHARS = 5_000_000


class TxtExtractor(BaseExtractor):
    """Lê arquivos ``.txt`` preservando o conteúdo como documento textual."""

    name = "texto"
    suffixes = frozenset({".txt"})

    def extract(self, path: Path, *, max_rows: int = 100_000) -> ExtractionResult:
        result = ExtractionResult()
        text = read_text_lines(path)

        if len(text) > _MAX_TEXT_CHARS:
            result.warnings.append(
                f"texto truncado em {_MAX_TEXT_CHARS:,} caracteres.".replace(",", ".")
            )
            text = text[:_MAX_TEXT_CHARS]

        if text.strip():
            result.texts.append(TextBlock(content=text.strip(), location="corpo do arquivo"))

        ok, delimiter = try_sniff(text)
        if ok and delimiter is not None:
            table = text_stream_to_table(text, name=path.stem, max_rows=max_rows)
            if table is not None:
                result.tables.append(table)
        return result


def try_sniff(text: str) -> tuple[bool, str | None]:
    """Tenta identificar cabeçalho e separador sem lançar exceção."""
    sample = "\n".join(text.splitlines()[:50])
    if not sample.strip():
        return False, None
    from .spreadsheet import detect_delimiter  # noqa: PLC0415 - evita ciclo de import

    delimiter = detect_delimiter(sample)
    if sample.count(delimiter) < 2:
        return False, None
    return sniff_has_header(sample), delimiter
