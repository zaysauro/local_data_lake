"""Extração de PDF: texto por página e tabelas detectadas.

Estratégia dupla:

1. ``pdfplumber`` (preferido) fornece texto com layout e ``extract_tables()``;
2. ``pypdf`` é usado como fallback quando o primeiro não está instalado.

PDFs digitalizados (imagem) não têm camada de texto: o pipeline registra o
status ``sem_texto`` e sugere OCR, em vez de falhar silenciosamente.
"""

from __future__ import annotations

from pathlib import Path

from ..logging_setup import get_logger
from ..models import ExtractionResult, TableData, TextBlock
from .base import (
    BaseExtractor,
    ExtractionError,
    clean_text,
    looks_like_header,
    normalize_headers,
)

logger = get_logger("extract.pdf")

#: Limite de caracteres por documento (página) para não explodir o SQLite.
MAX_TEXT_CHARS = 2_000_000


class PdfExtractor(BaseExtractor):
    """Extrai texto e tabelas de arquivos PDF."""

    name = "pdf"
    suffixes = frozenset({".pdf"})

    def extract(self, path: Path, *, max_rows: int = 100_000) -> ExtractionResult:
        try:
            return self._extract_with_pdfplumber(path, max_rows=max_rows)
        except ImportError:
            logger.debug("pdfplumber ausente; tentando pypdf em %s", path.name)
            return self._extract_with_pypdf(path)

    # ------------------------------------------------------------ pdfplumber
    def _extract_with_pdfplumber(self, path: Path, *, max_rows: int) -> ExtractionResult:
        import pdfplumber  # noqa: PLC0415 - dependência opcional

        result = ExtractionResult()
        try:
            pdf = pdfplumber.open(path)
        except Exception as exc:
            raise ExtractionError(f"PDF não pôde ser aberto ({exc}). Pode estar protegido por senha.") from exc

        try:
            result.metadata["paginas"] = len(pdf.pages)
            for page_number, page in enumerate(pdf.pages, start=1):
                location = f"página {page_number}"
                try:
                    text = page.extract_text(x_tolerance=2, y_tolerance=3) or ""
                except Exception as exc:  # página problemática não derruba o arquivo
                    result.warnings.append(f"{location}: falha ao extrair texto ({exc}).")
                    text = ""

                if text.strip():
                    result.texts.append(
                        TextBlock(content=text.strip()[:MAX_TEXT_CHARS], location=location, kind="texto")
                    )

                try:
                    tables = page.extract_tables() or []
                except Exception as exc:
                    result.warnings.append(f"{location}: falha ao extrair tabelas ({exc}).")
                    tables = []

                for table_index, raw_table in enumerate(tables, start=1):
                    table = _pdf_table(
                        raw_table,
                        name=f"pagina_{page_number}_tabela_{table_index}",
                        location=location,
                        max_rows=max_rows,
                    )
                    if table is not None:
                        result.tables.append(table)
        finally:
            pdf.close()

        if result.is_empty():
            result.warnings.append(
                "PDF sem camada de texto (provavelmente digitalizado). Aplique OCR (ex.: ocrmypdf) e reindexe."
            )
        return result

    # ----------------------------------------------------------------- pypdf
    def _extract_with_pypdf(self, path: Path) -> ExtractionResult:
        try:
            from pypdf import PdfReader  # noqa: PLC0415
        except ImportError as exc:
            raise ExtractionError(
                "Nenhum leitor de PDF instalado. Execute: pip install pdfplumber"
            ) from exc

        result = ExtractionResult()
        try:
            reader = PdfReader(str(path))
            if reader.is_encrypted:
                try:
                    reader.decrypt("")
                except Exception as exc:
                    raise ExtractionError("PDF protegido por senha.") from exc
        except ExtractionError:
            raise
        except Exception as exc:
            raise ExtractionError(f"PDF inválido: {exc}") from exc

        result.metadata["paginas"] = len(reader.pages)
        for page_number, page in enumerate(reader.pages, start=1):
            try:
                text = (page.extract_text() or "").strip()
            except Exception as exc:
                result.warnings.append(f"página {page_number}: falha ao extrair texto ({exc}).")
                continue
            if text:
                result.texts.append(
                    TextBlock(content=text[:MAX_TEXT_CHARS], location=f"página {page_number}")
                )
        if result.is_empty():
            result.warnings.append("PDF sem camada de texto; aplique OCR e reindexe.")
        return result


def _pdf_table(
    raw_table: list[list[str | None]],
    *,
    name: str,
    location: str,
    max_rows: int,
) -> TableData | None:
    """Normaliza uma tabela bruta do pdfplumber.

    Remove colunas e linhas vazias, decide se a primeira linha é cabeçalho (por
    heurística) e aplica os mesmos limites de tamanho das planilhas.
    """
    matrix: list[list[str | None]] = []
    for row in raw_table:
        values = [clean_text(cell) for cell in row]
        if any(value is not None for value in values):
            matrix.append(values)
    if len(matrix) < 2:
        return None

    width = max(len(row) for row in matrix)
    matrix = [row + [None] * (width - len(row)) for row in matrix]

    # Descarta colunas 100% vazias.
    keep = [idx for idx in range(width) if any(row[idx] for row in matrix)]
    if not keep:
        return None
    matrix = [[row[idx] for idx in keep] for row in matrix]

    if looks_like_header(matrix[0]):
        headers = normalize_headers(matrix[0])
        body = matrix[1:]
    else:
        headers = [f"coluna_{idx}" for idx in range(1, len(keep) + 1)]
        body = matrix

    if not body:
        return None
    if len(body) > max_rows:
        body = body[:max_rows]
    return TableData(name=name, origin="pdf", location=location, columns=headers, rows=body)
