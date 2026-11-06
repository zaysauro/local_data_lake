"""Extração de planilhas Excel (``.xlsx``/``.xlsm``/``.xls``) e CSV.

Cada aba (ou o CSV inteiro) se torna uma :class:`~ldl.models.TableData` com
cabeçalhos normalizados. A leitura é feita aba por aba para não carregar o
arquivo inteiro em memória de uma vez.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

from ..logging_setup import get_logger
from ..models import ExtractionResult, TableData
from .base import BaseExtractor, ExtractionError, clean_text, normalize_headers

logger = get_logger("extract.spreadsheet")

#: Codificações tentadas em CSV/TXT, na ordem (Windows costuma usar cp1252).
ENCODINGS: tuple[str, ...] = ("utf-8-sig", "utf-8", "cp1252", "latin-1")

_SAMPLE_BYTES = 64 * 1024


def require_pandas() -> Any:
    """Importa pandas sob demanda com mensagem de instalação amigável."""
    try:
        import pandas as pd  # noqa: PLC0415 - import tardio proposital
    except ImportError as exc:  # pragma: no cover - depende do ambiente
        raise ExtractionError(
            "pandas não está instalado. Execute: pip install pandas openpyxl"
        ) from exc
    return pd


def detect_encoding(path: Path) -> str:
    """Descobre a codificação de um arquivo texto lendo apenas uma amostra."""
    with path.open("rb") as handle:
        sample = handle.read(_SAMPLE_BYTES)
    if sample.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    for encoding in ENCODINGS:
        try:
            sample.decode(encoding)
            return encoding
        except UnicodeDecodeError:
            continue
    return "latin-1"


def detect_delimiter(sample: str) -> str:
    """Detecta o separador de CSV (``,``, ``;``, tab, ``|``)."""
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        # Heurística: o separador mais frequente na primeira linha não vazia.
        first_line = next((line for line in sample.splitlines() if line.strip()), "")
        counts = {sep: first_line.count(sep) for sep in (";", ",", "\t", "|")}
        return max(counts, key=counts.get) if any(counts.values()) else ","


def dataframe_to_table(
    df: Any,
    *,
    name: str,
    origin: str,
    location: str,
    max_rows: int,
    warnings: list[str],
) -> TableData | None:
    """Converte um ``DataFrame`` em :class:`TableData` limpa.

    Remove linhas/colunas totalmente vazias, normaliza cabeçalhos e trunca em
    ``max_rows`` (registrando aviso quando isso acontece).
    """
    if df is None or df.shape[0] == 0:
        return None

    df = df.dropna(axis=0, how="all").dropna(axis=1, how="all")
    if df.shape[0] == 0 or df.shape[1] == 0:
        return None

    columns = normalize_headers(list(df.columns))
    rows: list[list[str | None]] = []
    truncated = False
    for record in df.itertuples(index=False, name=None):
        if len(rows) >= max_rows:
            truncated = True
            break
        values = [clean_text(value) for value in record]
        if all(value is None for value in values):
            continue
        rows.append(values)
    if not rows:
        return None
    if truncated:
        warnings.append(f"{location}: limitado a {max_rows} linhas (use --max-rows para ampliar).")

    return TableData(name=name, origin=origin, location=location, columns=columns, rows=rows)


class SpreadsheetExtractor(BaseExtractor):
    """Lê todas as abas de um arquivo Excel."""

    name = "excel"
    suffixes = frozenset({".xlsx", ".xlsm", ".xltx", ".xls"})

    def extract(self, path: Path, *, max_rows: int = 100_000) -> ExtractionResult:
        pd = require_pandas()
        result = ExtractionResult()

        engine = "xlrd" if path.suffix.lower() == ".xls" else "openpyxl"
        try:
            excel = pd.ExcelFile(path, engine=engine)
        except ImportError as exc:
            raise ExtractionError(
                f"Engine '{engine}' ausente para {path.suffix}. "
                + ("Execute: pip install xlrd" if engine == "xlrd" else "Execute: pip install openpyxl")
            ) from exc
        except Exception as exc:
            raise ExtractionError(f"não foi possível abrir a planilha: {exc}") from exc

        try:
            sheet_names: list[str] = list(excel.sheet_names)
            result.metadata["abas"] = len(sheet_names)
            for sheet in sheet_names:
                try:
                    df = excel.parse(sheet, dtype=object, header=0)
                except Exception as exc:  # aba corrompida não invalida o arquivo
                    result.warnings.append(f"aba '{sheet}' ignorada: {exc}")
                    logger.warning("Aba %s de %s falhou: %s", sheet, path.name, exc)
                    continue

                # Cabeçalho em linhas mescladas costuma gerar "Unnamed: N":
                # nesse caso o nome neutro "coluna_N" é mais útil.
                table = dataframe_to_table(
                    df,
                    name=sheet,
                    origin="sheet",
                    location=f"aba {sheet}",
                    max_rows=max_rows,
                    warnings=result.warnings,
                )
                if table is None:
                    result.warnings.append(f"aba '{sheet}' está vazia.")
                else:
                    result.tables.append(table)
        finally:
            excel.close()

        if not result.tables:
            result.warnings.append("nenhuma aba com dados foi encontrada.")
        return result


class CsvExtractor(BaseExtractor):
    """Lê CSV com detecção de encoding e separador."""

    name = "csv"
    suffixes = frozenset({".csv"})

    def extract(self, path: Path, *, max_rows: int = 100_000) -> ExtractionResult:
        pd = require_pandas()
        result = ExtractionResult()

        encoding = detect_encoding(path)
        try:
            with path.open("r", encoding=encoding, errors="replace") as handle:
                sample = handle.read(_SAMPLE_BYTES)
        except OSError as exc:
            raise ExtractionError(f"falha ao ler o CSV: {exc}") from exc

        delimiter = detect_delimiter(sample)
        result.metadata.update({"encoding": encoding, "delimiter": delimiter})

        try:
            df = pd.read_csv(
                path,
                sep=delimiter,
                encoding=encoding,
                dtype=object,
                skip_blank_lines=True,
                on_bad_lines="warn",
            )
        except Exception as exc:
            raise ExtractionError(f"CSV inválido: {exc}") from exc

        table = dataframe_to_table(
            df,
            name=path.stem,
            origin="csv",
            location=f"csv (sep='{delimiter}')",
            max_rows=max_rows,
            warnings=result.warnings,
        )
        if table is None:
            result.warnings.append("CSV sem linhas de dados.")
        else:
            result.tables.append(table)
        return result


def read_text_lines(path: Path) -> str:
    """Lê um arquivo texto tentando as codificações usuais do Windows."""
    raw = path.read_bytes()
    for encoding in ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def sniff_has_header(sample: str) -> bool:
    """Indica se a primeira linha de um texto delimitado parece cabeçalho."""
    try:
        return csv.Sniffer().has_header(sample)
    except csv.Error:
        return False


def text_stream_to_table(text: str, *, name: str, max_rows: int) -> TableData | None:
    """Converte conteúdo delimitado (TXT) em tabela, se houver estrutura."""
    sample = "\n".join(text.splitlines()[:20])
    delimiter = detect_delimiter(sample)
    if sample.count(delimiter) == 0:
        return None
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows_raw = [row for _, row in zip(range(max_rows + 1), reader, strict=False) if any(cell.strip() for cell in row)]
    if len(rows_raw) < 3:
        return None
    header, *body = rows_raw
    return TableData(
        name=name,
        origin="txt",
        location=f"txt (sep='{delimiter}')",
        columns=normalize_headers(header),
        rows=[[clean_text(cell) for cell in row] for row in body[:max_rows]],
    )
